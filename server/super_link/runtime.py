"""Small host adapter around existing runs, tools and post-process finalization.

No workflow imports. Worker identity is resolved from persisted ownership, never
accepted in a model payload. Recovery requires a recorded process-exit witness.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from server import artifacts, store
from server.config import run_dir_for
from server.run_modes import pipeline_for_mode
from server.super_link import events, handoff, safe_fs, service
from server.super_link import models as sl
from server.super_link.contracts import (
    CollaborationError,
    EvidenceDelivery,
    PackageDelivery,
    SenderBinding,
    parse_content,
)
from server.super_link.evidence import sha256_bytes
from server.super_link.sources import RunTrees


async def binding_for(session: AsyncSession, run_id: uuid.UUID) -> SenderBinding | None:
    run = await session.get(store.Run, run_id)
    if run is None:
        return None
    member = await session.scalar(
        select(sl.SuperLinkParticipant).where(sl.SuperLinkParticipant.session_id == run.session_id)
    )
    if member is None:
        return None
    space = await session.get(sl.SuperLinkSpace, member.space_id)
    if space is None or space.user_id != run.user_id:
        raise CollaborationError("invalid_sender_binding")
    if run.pipeline_id != pipeline_for_mode(member.role):
        raise CollaborationError("participant_mode_mismatch")
    owner = await session.get(store.User, run.user_id)
    if owner is None or owner.status != "active":
        # A disabled owner's Run may not keep producing or accepting deliveries.
        raise CollaborationError("registration_closed")
    research = await session.get(store.Session, run.session_id)
    if research is not None and research.deleted_at is not None:
        raise CollaborationError("session_not_available")
    return SenderBinding(run.user_id, member.space_id, member.id, run.id)


async def prepare(run_id: uuid.UUID, expected_head: uuid.UUID | None) -> dict[str, Any] | None:
    """Persist execution before launching the process; provide public peer metadata."""
    async with store.get_sessionmaker().begin() as session:
        binding = await binding_for(session, run_id)
        if binding is None:
            return None
        run = await session.get(store.Run, run_id)
        if run is None or run.status not in {"queued", "running"}:
            raise CollaborationError("run_not_launchable")
        space = await session.get(sl.SuperLinkSpace, binding.space_id, with_for_update=True)
        dispatch = await session.scalar(
            select(store.RunDispatch).where(store.RunDispatch.run_id == run_id)
        )
        # A pause drains work already handed to the orchestrator. The dispatch
        # fence serializes that handoff with pause; stop never grants this exception.
        admitted = dispatch is not None and dispatch.status in {"claimed", "dispatched"}
        if (
            space is None
            or space.control_state in {"stopping", "stopped"}
            or (space.paused and not admitted)
        ):
            raise CollaborationError("space_paused")
        old = await session.get(sl.SuperLinkFinalization, run_id)
        if old is not None:
            raise CollaborationError("run_already_prepared")
        from server.config import get_config

        finalization = sl.SuperLinkFinalization(
            run_id=run_id,
            expected_head_run_id=expected_head,
            evidence_version=max(0, int(get_config().super_link_evidence_contract or 0)),
        )
        session.add(finalization)
        from server.super_link.inbox import freeze_access

        inbox_count = await freeze_access(session, binding, space.goal_version)
        peers = list(
            await session.scalars(
                select(sl.SuperLinkParticipant).where(
                    sl.SuperLinkParticipant.space_id == binding.space_id,
                    sl.SuperLinkParticipant.id != binding.participant_id,
                )
            )
        )
        await _stage_finalization(session, binding, finalization, phase="prepared")
        contract = await handoff.for_run(session, run_id)
        if contract is not None and contract.contract_version != handoff.CONTRACT_VERSION:
            # A bound Run with an unsupported contract is blocked, never silently
            # downgraded to the ordinary completion rules.
            raise CollaborationError("unknown_contract_version")
        await events.seal_changes(session)
        context: dict[str, Any] = {
            "evidence_version": finalization.evidence_version or 0,
            "goal": space.goal,
            "goal_version": space.goal_version,
            "participant_id": str(binding.participant_id),
            "peers": [{"participant_id": str(peer.id), "role": peer.role} for peer in peers],
            "informational_inbox": {
                "count": inbox_count,
                "tool": "read_super_link_inbox",
                "note": "可按需读取本轮启动前已通过检查的信息交付；读取不等于采纳或执行。",
            },
        }
        if contract is not None:
            # The Worker only enables the handoff gate when the host advertises it.
            context["handoff_version"] = contract.contract_version
            if contract.task_kind == "recovery":
                context["handoff_recovery"] = {
                    "origin_run_id": str(contract.parent_run_id)
                    if contract.parent_run_id
                    else None,
                    "recovery_index": contract.recovery_index,
                    "source_message_id": (
                        str(contract.source_message_id) if contract.source_message_id else None
                    ),
                    "note": "复用本方既有成果；缺失证据须显式补查或结束，不得声称仍然最新。",
                }
        return context


async def require_session_mode(session_id: uuid.UUID, pipeline_id: str) -> None:
    """Reject a wrong-mode human request before uploads or a queued Run is created."""
    async with store.get_sessionmaker()() as session:
        member = await session.scalar(
            select(sl.SuperLinkParticipant).where(
                sl.SuperLinkParticipant.session_id == session_id,
            )
        )
        if member is not None and pipeline_id != pipeline_for_mode(member.role):
            raise CollaborationError("participant_mode_mismatch")


def _check_evidence_contract(content: Any, advertised: int | None) -> None:
    """Fail closed on version/declaration mismatch; never accept a silent degrade.

    ``advertised`` is the version frozen for this Run at dispatch, not the current
    global setting: a config change must not enable or disable an existing Run.
    """
    enabled = (advertised or 0) >= 3
    if enabled and not isinstance(content, PackageDelivery):
        raise CollaborationError("evidence_contract_required")
    if not enabled and isinstance(content, PackageDelivery):
        raise CollaborationError("evidence_contract_not_advertised")
    if not isinstance(content, PackageDelivery):
        return
    if (
        content.declaration in {"materials_support", "independent_verification"}
        and content.package is None
    ):
        raise CollaborationError("evidence_package_required")


async def register_from_worker(run_id: uuid.UUID, payload: dict[str, Any]) -> dict[str, Any]:
    """Only explicit delivery registration is exposed; no publish/review/launch RPC."""
    if set(payload) - {
        "recipient_id",
        "registration_key",
        "content",
        "in_reply_to",
        "revises_message_id",
    }:
        raise CollaborationError("unknown_delivery_field")
    async with store.get_sessionmaker().begin() as session:
        binding = await binding_for(session, run_id)
        if binding is None:
            raise CollaborationError("run_not_bound")
        space = await session.get(sl.SuperLinkSpace, binding.space_id, with_for_update=True)
        finalization = await session.get(sl.SuperLinkFinalization, run_id)
        run = await session.get(store.Run, run_id)
        if (
            space is None
            or space.control_state in {"stopping", "stopped"}
            or finalization is None
            or finalization.state != "executing"
            or finalization.worker_exited_at is not None
            or run is None
            or run.status not in {"queued", "running"}
        ):
            raise CollaborationError("registration_closed")
        content = parse_content(payload["content"])
        finalization = await session.get(sl.SuperLinkFinalization, run_id)
        _check_evidence_contract(content, finalization.evidence_version if finalization else 0)
        row = await service.register(
            session,
            binding=binding,
            recipient_id=uuid.UUID(payload["recipient_id"]),
            registration_key=uuid.UUID(payload["registration_key"]),
            content=content,
            in_reply_to=uuid.UUID(payload["in_reply_to"]) if payload.get("in_reply_to") else None,
            revises_message_id=uuid.UUID(payload["revises_message_id"])
            if payload.get("revises_message_id")
            else None,
        )
        # The obligation's outcome is committed with the message: a receipt can
        # never exist for a rolled-back delivery, and prose cannot set it.
        await handoff.record_registration(session, run_id=run_id, message=row)
        await events.seal_changes(session)
        result: dict[str, Any] = {
            "ok": True,
            "message_id": str(row.id),
            "state": row.state,
            "published": False,
            "note": "登记成功；收尾、旁路和执行受理尚未完成",
        }
        obligation = await handoff.for_run(session, run_id)
        if obligation is not None:
            result["handoff"] = {
                "outcome": obligation.outcome,
                "outcome_version": obligation.outcome_version,
            }
        return result


async def prepare_from_worker(run_id: uuid.UUID, payload: dict[str, Any]) -> dict[str, Any]:
    """Stable entry point for the ``prepare_evidence`` channel operation.

    Implementation lives in ``prepare`` so that the three-phase transaction and
    the source readers stay readable; this wrapper keeps the documented host
    surface (``runtime.prepare_from_worker``) and avoids an import cycle.
    """
    from server.super_link.prepare import prepare_from_worker as _prepare

    return await _prepare(run_id, payload)


async def witness_exit(run_id: uuid.UUID, exit_code: int | None) -> None:
    """Called only after the parent observed process exit; safe to retry."""
    if exit_code is None:
        return
    async with store.get_sessionmaker().begin() as session:
        row = await session.get(sl.SuperLinkFinalization, run_id, with_for_update=True)
        if row is not None and row.worker_exited_at is None:
            row.worker_exited_at = datetime.now(UTC)
            row.exit_code = exit_code
            if row.state not in {"ready", "failed"}:
                row.state = "pending"
            binding = await binding_for(session, run_id)
            if binding is not None:
                await _stage_finalization(session, binding, row, phase="witness_exit", version="1")
                await events.seal_changes(session)


async def launch_failed(run_id: uuid.UUID) -> None:
    """No process was created; release the queue without publishing anything."""
    async with store.get_sessionmaker().begin() as session:
        row = await session.get(sl.SuperLinkFinalization, run_id, with_for_update=True)
        if row is not None and row.state == "executing":
            row.state, row.error_code = "failed", "worker_launch_failed"
            binding = await binding_for(session, run_id)
            if binding is not None:
                await _stage_finalization(session, binding, row, phase="launch_failed", version="1")
                await events.seal_changes(session)


async def _stage_finalization(
    session: AsyncSession,
    binding: SenderBinding,
    row: sl.SuperLinkFinalization,
    *,
    phase: str,
    version: str | None = None,
) -> None:
    await events.stage_for_space(
        session,
        binding.space_id,
        type="sl.finalization.changed",
        change_key=f"finalization:{row.run_id}:{phase}:{version or row.recovery_attempts}",
        data={
            "state": row.state,
            "worker_exited": row.worker_exited_at is not None,
            "exit_code": row.exit_code,
            "error_code": row.error_code,
            "recovery_attempts": row.recovery_attempts,
        },
        invalidate=("runs", "deliveries", "actions"),
        source_kind="run",
        source_id=str(row.run_id),
        participant_id=binding.participant_id,
        run_id=row.run_id,
    )


def _read_evidence(run_id: uuid.UUID, rel_path: str, digest: str) -> str:
    path = artifacts.resolve_artifact_path(run_id.hex, rel_path)
    if path is None:
        raise CollaborationError("evidence_not_accessible")
    # Bound memory before reading, then verify the bytes actually read.
    with path.open("rb") as stream:
        data = stream.read(64_001)
    if len(data) > 64_000:
        raise CollaborationError("evidence_too_large")
    if hashlib.sha256(data).hexdigest() != digest:
        raise CollaborationError("evidence_digest_mismatch")
    try:
        return data.decode("utf-8")
    except UnicodeError as exc:
        raise CollaborationError("evidence_not_utf8") from exc


async def artifact_evidence_rows(
    session: AsyncSession,
    *,
    message_id: uuid.UUID,
    source_run_id: uuid.UUID,
    content: EvidenceDelivery,
) -> list[sl.SuperLinkEvidence]:
    """Build (but do not persist) the v2 evidence rows for one delivery.

    Separate from persisting so registration can measure the review input first;
    a refusal then leaves no evidence row behind.
    """
    if len({item.rel_path for item in content.artifacts}) != len(content.artifacts):
        raise CollaborationError("duplicate_evidence")
    for ref in content.artifacts:
        artifact = await session.get(store.Artifact, (source_run_id, ref.rel_path))
        if artifact is None or artifact.sha256 != ref.sha256:
            raise CollaborationError("evidence_not_archived")
    rows: list[sl.SuperLinkEvidence] = []
    for ref in content.artifacts:
        text = await asyncio.to_thread(_read_evidence, source_run_id, ref.rel_path, ref.sha256)
        rows.append(
            sl.SuperLinkEvidence(
                message_id=message_id,
                rel_path=ref.rel_path,
                sha256=ref.sha256,
                text=text,
            )
        )
    return rows


async def snapshot_evidence(
    session: AsyncSession, message: sl.SuperLinkMessage, content: EvidenceDelivery
) -> None:
    """Snapshot registered final outputs into immutable delivery-owned text."""
    for row in await artifact_evidence_rows(
        session,
        message_id=message.id,
        source_run_id=message.source_run_id,
        content=content,
    ):
        session.add(row)


def _parse_source_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or value in {"", "unknown"}:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return None


def _read_package_item(
    run_id: uuid.UUID, package_id: uuid.UUID, file_name: str, limit: int
) -> bytes:
    """Read one staged item through non-following descriptors, like preparation."""
    if not file_name or "/" in file_name or file_name in {".", ".."}:
        raise CollaborationError("package_corrupt")
    trees = RunTrees(run_id=run_id, run_dir=run_dir_for(run_id.hex))
    try:
        parent = safe_fs.open_chain(
            trees.run_dir,
            ("ws", "outputs", "scratch", "superlink-evidence", str(package_id), "v1"),
        )
    except OSError as exc:
        raise CollaborationError("package_corrupt") from exc
    try:
        return safe_fs.read_child(parent, file_name, limit)
    except OSError as exc:
        raise CollaborationError("package_corrupt") from exc
    finally:
        os.close(parent)


async def package_evidence_parts(
    session: AsyncSession,
    *,
    message_id: uuid.UUID,
    space_id: uuid.UUID,
    source_run_id: uuid.UUID,
    goal_version: int,
    content: PackageDelivery,
) -> tuple[sl.SuperLinkEvidencePackage | None, list[sl.SuperLinkEvidence]]:
    """Read, verify and size a v3 package without writing anything.

    Returns ``(package, rows)`` ready to persist, or ``(None, [])`` for a
    declaration that carries no package. Registration measures the review input
    from these rows *before* the message exists, and hands the same rows to
    ``snapshot_package_evidence`` so the files are read only once.

    Each item file is bounded (≤64KB) and digest-checked before its text is
    stored; the manifest is the only source of metadata, so a package directory
    edited after preparation fails here instead of entering review.
    """
    ref = content.package
    if ref is None:
        # ``no_material_facts`` is legal and has nothing to snapshot.
        return None, []
    # Lock the package row before reading its files: GC marks the same row
    # ``discarded`` under ``FOR UPDATE`` and deletes the directory after commit,
    # so without this lock a registration could commit ``registered`` against
    # files GC had already removed.
    package = await session.get(sl.SuperLinkEvidencePackage, ref.package_id, with_for_update=True)
    if package is None:
        raise CollaborationError("package_not_found")
    if package.space_id != space_id or package.source_run_id != source_run_id:
        raise CollaborationError("package_owner_mismatch")
    if package.state == "registered":
        if package.message_id == message_id:
            return None, []
        raise CollaborationError("package_not_current")
    if package.state != "fixed":
        raise CollaborationError("package_not_current")
    if package.goal_version != goal_version:
        # A package prepared under an older goal cannot back a newer message.
        raise CollaborationError("package_not_current")
    if package.version != ref.package_version:
        raise CollaborationError("package_version_unsupported")
    if package.digest != ref.package_digest:
        raise CollaborationError("package_digest_mismatch")

    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    items = manifest.get("items")
    if not isinstance(items, list) or not items:
        raise CollaborationError("package_corrupt")
    expected_digest = sha256_bytes(
        json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    )
    if expected_digest != package.digest:
        raise CollaborationError("package_digest_mismatch")

    rows: list[sl.SuperLinkEvidence] = []
    for item in items:
        if not isinstance(item, dict):
            raise CollaborationError("package_corrupt")
        item_key = item.get("item_key")
        file_name = item.get("file")
        if not isinstance(item_key, str) or not isinstance(file_name, str):
            raise CollaborationError("package_corrupt")
        data = _read_package_item(source_run_id, package.id, file_name, 64_000)
        if len(data) > 64_000 or sha256_bytes(data) != item.get("sha256"):
            raise CollaborationError("package_corrupt")
        try:
            text = data.decode("utf-8")
        except UnicodeError as exc:
            raise CollaborationError("source_not_utf8") from exc
        collected = item.get("collected_at")
        collected_at = None
        if isinstance(collected, str) and collected:
            try:
                collected_at = datetime.fromisoformat(collected.replace("Z", "+00:00"))
            except ValueError:
                collected_at = None
        if content.declaration == "independent_verification" and item.get("material_type") not in {
            "tool_receipt_fragment",
            "original",
        }:
            # A synthesis cannot stand in for independent verification.
            raise CollaborationError("evidence_declaration_invalid")
        scope = item.get("verification_scope")
        rows.append(
            sl.SuperLinkEvidence(
                message_id=message_id,
                # A logical key, never a path: this column is not resolvable.
                rel_path=f"package/{package.id}/{item_key}",
                sha256=str(item.get("sha256")),
                text=text,
                item_key=item_key,
                material_type=item.get("material_type"),
                source_kind=item.get("source_kind"),
                source_ref=item.get("source_ref"),
                source_sha256=item.get("source_sha256"),
                locator_json=item.get("locator"),
                attests=",".join(item.get("attests") or []),
                collected_at=collected_at,
                source_time=_parse_source_time(item.get("source_time")),
                source_time_unknown=bool(item.get("source_time_unknown")),
                supports=item.get("supports"),
                source_run_id=(
                    uuid.UUID(str(item["source_run_id"])) if item.get("source_run_id") else None
                ),
                source_message_id=(
                    uuid.UUID(str(item["source_message_id"]))
                    if item.get("source_message_id")
                    else None
                ),
                verification_status=item.get("verification_status"),
                verification_scope_json=scope if isinstance(scope, list) else None,
            )
        )
    return package, rows


async def snapshot_package_evidence(
    session: AsyncSession,
    message: sl.SuperLinkMessage,
    content: PackageDelivery,
    *,
    parts: tuple[sl.SuperLinkEvidencePackage | None, list[sl.SuperLinkEvidence]] | None = None,
) -> None:
    """Persist the credibility rows from the manifest, in this transaction.

    ``parts`` lets registration reuse the rows it already read and measured, so a
    reviewed package is never read twice and a refused one leaves no row.
    """
    package, rows = parts or await package_evidence_parts(
        session,
        message_id=message.id,
        space_id=message.space_id,
        source_run_id=message.source_run_id,
        goal_version=message.goal_version,
        content=content,
    )
    if package is None:
        return
    session.add_all(rows)
    package.state = "registered"
    package.message_id = message.id
    await session.flush()


@asynccontextmanager
async def continuity_guard(run_id: uuid.UUID) -> AsyncIterator[bool]:
    """Serialize native ingestion with owner abandonment, including late callbacks."""
    async with store.get_sessionmaker().begin() as session:
        binding = await binding_for(session, run_id)
        if binding is None:
            yield False
            return
        await service._space(session, binding.user_id, binding.space_id)
        row = await session.get(sl.SuperLinkFinalization, run_id, with_for_update=True)
        yield row is not None and row.state not in {"failed", "ready"}


async def finalize(run_id: uuid.UUID) -> bool:
    """Publish all registered deliveries atomically, or retain a retryable reason."""
    async with store.get_sessionmaker().begin() as session:
        binding = await binding_for(session, run_id)
        if binding is None:
            return False
        # Same lock order as registration/publication.
        await service._space(session, binding.user_id, binding.space_id)
        row = await session.get(sl.SuperLinkFinalization, run_id, with_for_update=True)
        if row is None or row.worker_exited_at is None:
            return False
        run = await session.get(store.Run, run_id)
        # Stage before any early return: the fact is committed with this
        # transaction, and a later branch seals it alongside its own events.
        settled = (
            run is not None
            and run.status not in {"queued", "running"}
            and await handoff.settle_exit(session, run=run, finalization=row)
        )
        if row.state in {"ready", "failed"}:
            if settled:
                await events.seal_changes(session)
            return row.state == "ready"
        if run is None or run.status in {"queued", "running"}:
            return False
        if (
            row.exit_code != 0
            or run.status != "completed"
            or run.error
            or run.stopped_by
            not in {
                None,
                "",
                "no_tool",
                "final_answer",
            }
        ):
            row.state, row.error_code = "failed", "source_run_not_complete"
            row.retry_at = None
            await _stage_finalization(session, binding, row, phase=f"finalize:{row.error_code}")
            await events.seal_changes(session)
            return False
        source = await session.get(store.RunContextSource, run_id)
        if (
            source is None
            or source.session_id != run.session_id
            or source.pipeline_id != run.pipeline_id
            or not source.native_payload
            or (hashlib.sha256(source.native_payload.encode()).hexdigest() != source.native_sha256)
        ):
            row.error_code = "continuity_not_saved"
            await _stage_finalization(session, binding, row, phase=f"finalize:{row.error_code}")
            await events.seal_changes(session)
            return False
        try:
            await service.require_continuity_head(session, run, source)
            async with events.savepoint(session):
                messages = list(
                    await session.scalars(
                        select(sl.SuperLinkMessage).where(
                            sl.SuperLinkMessage.source_run_id == run_id,
                            sl.SuperLinkMessage.state == "registered",
                        )
                    )
                )
                for message in messages:
                    await service.publish(session, binding=binding, message_id=message.id)
        except (ValueError, OSError) as exc:
            row.error_code = str(exc) if isinstance(exc, CollaborationError) else "invalid_delivery"
            await _stage_finalization(session, binding, row, phase=f"finalize:{row.error_code}")
            await events.seal_changes(session)
            return False
        row.state, row.error_code = "ready", None
        row.retry_at = None
        await _stage_finalization(session, binding, row, phase="finalize:ready")
        await events.seal_changes(session)
        return True
