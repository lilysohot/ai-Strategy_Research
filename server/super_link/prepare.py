"""Host-side evidence preparation: the three-phase prepare entry point.

The phases are deliberately not one transaction (contracts §7.6.3):

* phase 1 (read-only) authorizes the Run and answers "same key, same request?";
* phase 1b (short transaction, committed) charges one *attempt* under a row lock;
* phase 2 (no transaction) reads sources and stages immutable files;
* phase 3 (independent transaction) re-checks authority and writes the package row.

Charging in phase 1b is what makes a failing selector finite: a rollback in
phase 3 can never refund it, and phase 2's file reads never hold a row lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from server import store
from server.config import run_dir_for
from server.super_link import events, handoff, safe_fs, sources
from server.super_link import models as sl
from server.super_link.contracts import CollaborationError
from server.super_link.evidence import (
    EVIDENCE_CONTRACT_VERSION,
    EXCERPT_CONTEXT_DEFAULT,
    MAX_ITEM_BYTES,
    MAX_ITEMS,
    MAX_PACKAGE_BYTES,
    MAX_PACKAGE_CHARS,
    PackedPackage,
    SourceMaterial,
    canonical_request,
    pack,
    request_digest,
    sha256_bytes,
)
from server.super_link.sources import PrepareCancelled, RunTrees, SourceState

#: Attempts, not packages: a read failure still costs, or retries are unbounded.
MAX_PREPARE_ATTEMPTS_PER_RUN = 6
MAX_PACKAGES_PER_RUN = 4
PREPARE_TIMEOUT_SECONDS = 12
STAGING_PREFIX = ".staging-"
_PAYLOAD_FIELDS = frozenset({"package_key", "declaration", "note", "selections"})


def _now() -> datetime:
    return datetime.now(UTC)


def _error(code: str, **detail: Any) -> CollaborationError:
    return CollaborationError(code, detail or None)


def _invalid_digest(payload: dict[str, Any]) -> str:
    """Stable digest for a request that could not be canonicalised."""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return sha256_bytes(raw.encode("utf-8"))


def _canonical_manifest_bytes(manifest: dict[str, Any]) -> bytes:
    return json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def _package_root(trees: RunTrees, package_id: uuid.UUID) -> Path:
    """The package's logical location; never reached by concatenating strings."""
    return trees.outputs / "scratch" / "superlink-evidence" / str(package_id)


def _unsafe() -> CollaborationError:
    return _error("prepare_failed", reason="unsafe_storage_path")


def _safe_remove_package(trees: RunTrees, package_id: uuid.UUID) -> None:
    """Delete one package directory only through verified, link-free descriptors."""
    ev_fd = None
    try:
        ev_fd = safe_fs.open_chain(
            trees.run_dir,
            ("ws", "outputs", "scratch", "superlink-evidence"),
        )
    except OSError:
        # A symlinked chain must never be followed, so there is nothing to clean.
        if ev_fd is not None:
            os.close(ev_fd)
        return
    fd = None
    try:
        fd = safe_fs.child_dir(ev_fd, str(package_id))
    except OSError:
        os.close(ev_fd)
        return
    try:
        safe_fs.empty_dir(fd)
    finally:
        os.close(fd)
        safe_fs.remove_entry(ev_fd, str(package_id))
        os.close(ev_fd)


def _stage(
    packed: PackedPackage,
    trees: RunTrees,
    package_id: uuid.UUID,
    *,
    cancel: threading.Event | None = None,
) -> str:
    """Write, fsync and rename items through descriptors opened without symlinks."""
    staging_name = f"{STAGING_PREFIX}{uuid.uuid4().hex}"
    try:
        pkg_fd = safe_fs.open_chain(
            trees.run_dir,
            ("ws", "outputs", "scratch", "superlink-evidence", str(package_id)),
            create=True,
        )
    except OSError as exc:
        raise _unsafe() from exc
    staging_fd = -1
    try:
        os.mkdir(staging_name, 0o700, dir_fd=pkg_fd)
        staging_fd = safe_fs.child_dir(pkg_fd, staging_name)
        for item in packed.items:
            if cancel is not None and cancel.is_set():
                raise PrepareCancelled()
            safe_fs.write_child(staging_fd, item.file_name, item.data)
        os.close(staging_fd)
        staging_fd = -1
        if cancel is not None and cancel.is_set():
            raise PrepareCancelled()
        try:
            # Rename is the commit point for the item set; an existing v1 means a
            # fixed package is already there and must not be overwritten.
            os.rename(staging_name, "v1", src_dir_fd=pkg_fd, dst_dir_fd=pkg_fd)
        except OSError as exc:
            raise _error("package_key_conflict") from exc
        raw = _canonical_manifest_bytes(packed.manifest)
        if sha256_bytes(raw) != packed.package_digest:
            raise _error("package_corrupt")
        temporary = f".manifest-{uuid.uuid4().hex}"
        safe_fs.write_child(pkg_fd, temporary, raw)
        if cancel is not None and cancel.is_set():
            raise PrepareCancelled()
        os.replace(temporary, "manifest.json", src_dir_fd=pkg_fd, dst_dir_fd=pkg_fd)
        # Seal through descriptors as well: a name-based chmod could land on a
        # swapped-in symlink between the rename and the call.
        version_fd = safe_fs.child_dir(pkg_fd, "v1")
        try:
            os.fchmod(version_fd, 0o555)
        finally:
            os.close(version_fd)
        os.fchmod(pkg_fd, 0o555)
        return str(_package_root(trees, package_id))
    except BaseException:
        if staging_fd >= 0:
            os.close(staging_fd)
        safe_fs.empty_dir(pkg_fd)
        raise
    finally:
        os.close(pkg_fd)


async def _ensure_budget_row(session: AsyncSession, run_id: uuid.UUID) -> None:
    """``INSERT ... ON CONFLICT DO NOTHING`` on the fixed lock row, per dialect."""
    bind = session.get_bind()
    dialect = getattr(getattr(bind, "dialect", None), "name", "")
    table = cast(Any, sl.SuperLinkPrepareBudget.__table__)
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:  # pragma: no cover - only PG and SQLite are supported deployments
        if await session.get(sl.SuperLinkPrepareBudget, run_id) is None:
            session.add(sl.SuperLinkPrepareBudget(run_id=run_id, used_attempts=0))
            await session.flush()
        return
    await session.execute(
        dialect_insert(table)
        .values(run_id=run_id, used_attempts=0)
        .on_conflict_do_nothing(index_elements=["run_id"])
    )


async def _reserve_attempt(
    run_id: uuid.UUID,
    *,
    package_key: uuid.UUID,
    digest: str,
    declaration: str | None,
) -> tuple[uuid.UUID, int]:
    """Charge one attempt under the budget row lock; committed before file IO."""
    attempt_id = uuid.uuid4()
    async with store.get_sessionmaker().begin() as session:
        await _ensure_budget_row(session, run_id)
        budget = await session.scalar(
            select(sl.SuperLinkPrepareBudget)
            .where(sl.SuperLinkPrepareBudget.run_id == run_id)
            .with_for_update()
        )
        assert budget is not None
        if budget.used_attempts >= MAX_PREPARE_ATTEMPTS_PER_RUN:
            raise _error("prepare_budget_exhausted")
        budget.used_attempts += 1
        session.add(
            sl.SuperLinkPrepareAttempt(
                id=attempt_id,
                source_run_id=run_id,
                package_key=package_key,
                request_digest=digest,
                declaration=declaration,
                started_at=_now(),
                outcome="started",
            )
        )
        used = budget.used_attempts
    return attempt_id, used


async def _finish_attempt(
    attempt_id: uuid.UUID, outcome: str, error_code: str | None = None
) -> None:
    async with store.get_sessionmaker().begin() as session:
        row = await session.get(sl.SuperLinkPrepareAttempt, attempt_id, with_for_update=True)
        if row is None:
            return
        row.outcome = outcome
        row.error_code = error_code
        row.finished_at = _now()


async def _audit_replay(
    run_id: uuid.UUID,
    *,
    package_key: uuid.UUID,
    digest: str,
    declaration: str | None,
) -> None:
    """Idempotent replay is audited but never charged."""
    async with store.get_sessionmaker().begin() as session:
        session.add(
            sl.SuperLinkPrepareAttempt(
                id=uuid.uuid4(),
                source_run_id=run_id,
                package_key=package_key,
                request_digest=digest,
                declaration=declaration,
                started_at=_now(),
                finished_at=_now(),
                outcome="replayed",
            )
        )


async def _collect_state(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    binding: Any,
    trees: RunTrees,
    canonical: dict[str, Any],
) -> SourceState:
    """Gather only database identity here; file bytes are read in phase 2.

    Reading recovery files or the inherited manifest at this point would happen
    before the attempt is charged and before the same-key decision, so a
    conflict could still scan the filesystem (and an unbounded recovery read
    could bypass the phase-2 timeout and scan budget).
    """
    inbox_ids = {
        selection["message_id"]
        for selection in canonical["selections"]
        if selection["source_kind"] == "inbox" and selection["message_id"]
    }
    inbox: dict[str, sources.InboxFact] = {}
    if inbox_ids:
        rows = (
            await session.execute(
                select(sl.SuperLinkMessage, sl.SuperLinkReview)
                .join(
                    sl.SuperLinkInboxAccess,
                    sl.SuperLinkInboxAccess.message_id == sl.SuperLinkMessage.id,
                )
                .join(
                    sl.SuperLinkReview,
                    sl.SuperLinkReview.message_id == sl.SuperLinkMessage.id,
                )
                .where(
                    sl.SuperLinkInboxAccess.run_id == run_id,
                    sl.SuperLinkMessage.id.in_([uuid.UUID(mid) for mid in inbox_ids]),
                    sl.SuperLinkMessage.recipient_id == binding.participant_id,
                    sl.SuperLinkMessage.space_id == binding.space_id,
                )
            )
        ).all()
        for message, review in rows:
            if (
                message.state != "published"
                or review.verdict not in {"pass", "caveat"}
                or review.goal_version != message.goal_version
            ):
                continue
            evidence_rows = list(
                await session.scalars(
                    select(sl.SuperLinkEvidence).where(
                        sl.SuperLinkEvidence.message_id == message.id
                    )
                )
            )
            by_ref: dict[str, str] = {}
            for row in evidence_rows:
                by_ref[row.rel_path] = row.text
                if row.item_key:
                    by_ref[row.item_key] = row.text
            body = message.content_json.get("body")
            inbox[str(message.id)] = sources.InboxFact(
                message_id=str(message.id),
                source_run_id=str(message.source_run_id),
                body=body if isinstance(body, str) else "",
                evidence=by_ref,
            )

    recovery_origin: str | None = None
    recovery_digests: frozenset[str] = frozenset()
    if any(item["source_kind"] == "recovery" for item in canonical["selections"]):
        contract = await handoff.for_run(session, run_id)
        if (
            contract is not None
            and contract.task_kind == "recovery"
            and contract.parent_run_id is not None
        ):
            origin = contract.parent_run_id
            digests = await session.scalars(
                select(store.Artifact.sha256).where(
                    store.Artifact.run_id == origin,
                    store.Artifact.sha256.is_not(None),
                )
            )
            recovery_origin = str(origin)
            recovery_digests = frozenset(
                digest for digest in digests if isinstance(digest, str) and digest
            )

    inherited_path = (
        trees.run_dir / "prior_resources.json"
        if any(item["source_kind"] == "inherited" for item in canonical["selections"])
        else None
    )
    return SourceState(
        trees=trees,
        inbox=inbox,
        recovery_origin=recovery_origin,
        recovery_digests=recovery_digests,
        inherited_path=inherited_path,
        # Receipts are read from the Run's nested ``run/corpus/*`` directories
        # (config.py:302), the same place the worker wrote them.
        # Captured once: the worker inherited this same value, and the host must
        # not mutate process environment to read a receipt.
        corpus_target=os.environ.get("CORPUS_TARGET_DB", ""),
    )


def _manifest_response(
    *,
    package_id: uuid.UUID,
    package_key: uuid.UUID,
    version: int,
    digest: str,
    request_digest_value: str,
    declaration: str,
    manifest: dict[str, Any],
    used_attempts: int,
    package_count: int,
) -> dict[str, Any]:
    items = []
    for item in manifest.get("items", []):
        if not isinstance(item, dict):
            continue
        entry = {key: value for key, value in item.items() if key not in {"file", "index"}}
        # A logical key, never a filesystem path the caller may resolve.
        entry["rel_path"] = f"package/{package_id}/{item.get('item_key')}"
        items.append(entry)
    return {
        "ok": True,
        "package_id": str(package_id),
        "package_key": str(package_key),
        "package_version": version,
        "package_digest": digest,
        "request_digest": request_digest_value,
        "declaration": declaration,
        "items": items,
        "limits": {
            "max_items": MAX_ITEMS,
            "max_item_bytes": MAX_ITEM_BYTES,
            "max_package_bytes": MAX_PACKAGE_BYTES,
            "max_package_chars": MAX_PACKAGE_CHARS,
            "excerpt_context_default": EXCERPT_CONTEXT_DEFAULT,
        },
        "remaining": {
            "prepare_calls": max(0, MAX_PREPARE_ATTEMPTS_PER_RUN - used_attempts),
            "packages": max(0, MAX_PACKAGES_PER_RUN - package_count),
        },
        "gaps": [],
        "note": "已准备不等于已登记、已发布或已通过；登记时引用 package_id/version/digest。",
    }


def _response_for_row(
    row: sl.SuperLinkEvidencePackage, *, used_attempts: int, package_count: int
) -> dict[str, Any]:
    manifest = row.manifest_json if isinstance(row.manifest_json, dict) else {}
    return _manifest_response(
        package_id=row.id,
        package_key=row.package_key,
        version=row.version,
        digest=row.digest,
        request_digest_value=row.request_digest,
        declaration=row.declaration,
        manifest=manifest,
        used_attempts=used_attempts,
        package_count=package_count,
    )


def _pack_and_stage(
    *,
    trees: RunTrees,
    package_id: uuid.UUID,
    canonical: dict[str, Any],
    state: SourceState,
    digests: dict[str, Any],
    cancel: threading.Event | None = None,
) -> PackedPackage:
    def reader(selection: dict[str, Any]) -> SourceMaterial:
        state.check_cancelled()
        return sources.read_source(selection, state)

    if cancel is not None and cancel.is_set():
        raise PrepareCancelled()
    packed = pack(
        package_key=str(digests["package_key"]),
        declaration=canonical["declaration"],
        note=canonical["note"],
        selections=canonical["selections"],
        reader=reader,
    )
    if packed.request_digest != digests["request_digest"]:
        # The packer must agree with phase 1's digest or a retry would compare
        # against a different request than the one that was charged.
        raise _error("prepare_request_changed")
    _stage(packed, trees, package_id, cancel=cancel)
    return packed


async def _persist(
    *,
    run_id: uuid.UUID,
    package_id: uuid.UUID,
    package_key: uuid.UUID,
    digest: str,
    request_digest_value: str,
    declaration: str,
    canonical: dict[str, Any],
    packed: PackedPackage,
    attempt_id: uuid.UUID,
    expected_goal_version: int,
) -> tuple[sl.SuperLinkEvidencePackage, bool]:
    from server.super_link.runtime import binding_for

    total_bytes = sum(int(item["bytes"]) for item in packed.manifest["items"])
    total_chars = sum(int(item["chars"]) for item in packed.manifest["items"])
    async with store.get_sessionmaker().begin() as session:
        binding = await binding_for(session, run_id)
        if binding is None:
            raise _error("run_not_bound")
        space = await session.scalar(
            select(sl.SuperLinkSpace)
            .where(sl.SuperLinkSpace.id == binding.space_id)
            .with_for_update()
        )
        finalization = await session.get(sl.SuperLinkFinalization, run_id, with_for_update=True)
        run = await session.get(store.Run, run_id)
        research = await session.get(store.Session, run.session_id) if run else None
        if (
            space is None
            or finalization is None
            or finalization.state != "executing"
            or finalization.worker_exited_at is not None
            or run is None
            or run.status not in {"queued", "running"}
            or space.control_state in {"stopping", "stopped"}
            or research is None
            or research.deleted_at is not None
        ):
            raise _error("registration_closed")
        if space.paused:
            raise _error("space_paused")
        if space.goal_version != expected_goal_version:
            # The materials were read under one goal; stamping them with a newer
            # version would claim they were selected for a goal nobody asked.
            raise _error("session_not_available", reason="goal_version_changed")
        existing = await session.scalar(
            select(sl.SuperLinkEvidencePackage).where(
                sl.SuperLinkEvidencePackage.source_run_id == run_id,
                sl.SuperLinkEvidencePackage.package_key == package_key,
            )
        )
        if existing is not None:
            if existing.state != "fixed" or existing.goal_version != expected_goal_version:
                raise _error("package_not_current")
            if existing.request_digest != request_digest_value:
                raise _error("package_key_conflict")
            row = await session.get(sl.SuperLinkPrepareAttempt, attempt_id, with_for_update=True)
            if row is not None:
                row.outcome, row.finished_at = "replayed", _now()
            return existing, True
        # Phase 1 counted packages without a lock, so concurrent requests could
        # each see room. The space row is locked above; count again here.
        committed = int(
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkEvidencePackage)
                .where(
                    sl.SuperLinkEvidencePackage.source_run_id == run_id,
                    sl.SuperLinkEvidencePackage.state.in_(["fixed", "registered"]),
                )
            )
            or 0
        )
        if committed >= MAX_PACKAGES_PER_RUN:
            raise _error("package_limit_exceeded")
        row = sl.SuperLinkEvidencePackage(
            id=package_id,
            space_id=binding.space_id,
            source_run_id=run_id,
            participant_id=binding.participant_id,
            goal_version=space.goal_version,
            package_key=package_key,
            version=1,
            digest=digest,
            request_digest=request_digest_value,
            item_count=len(packed.items),
            total_bytes=total_bytes,
            total_chars=total_chars,
            declaration=declaration,
            note=canonical["note"],
            manifest_json=packed.manifest,
            state="fixed",
        )
        session.add(row)
        await session.flush()
        await events.stage_for_space(
            session,
            binding.space_id,
            type="sl.evidence.changed",
            change_key=f"evidence:{package_id}:fixed",
            data={
                "package_id": str(package_id),
                "package_key": str(package_key),
                "package_version": 1,
                "digest": digest,
                "item_count": len(packed.items),
                "total_bytes": total_bytes,
            },
            invalidate=("deliveries", "runs"),
            source_kind="run",
            source_id=str(run_id),
            participant_id=binding.participant_id,
            run_id=run_id,
        )
        attempt = await session.get(sl.SuperLinkPrepareAttempt, attempt_id, with_for_update=True)
        if attempt is not None:
            attempt.outcome, attempt.finished_at = "ok", _now()
        await events.seal_changes(session)
        return row, False


async def prepare_from_worker(run_id: uuid.UUID, payload: dict[str, Any]) -> dict[str, Any]:
    """Prepare one bounded package; every failure is a stable, content-free code."""
    if not isinstance(payload, dict) or set(payload) - _PAYLOAD_FIELDS:
        raise _error("unknown_prepare_field")
    raw_key = payload.get("package_key")
    try:
        package_key = uuid.UUID(str(raw_key))
    except (TypeError, ValueError) as exc:
        raise _error("invalid_selection", field="package_key") from exc
    trees = RunTrees(run_id=run_id, run_dir=run_dir_for(run_id.hex))

    # Phase 1a: authorize the Run before anything is read or charged.
    async with store.get_sessionmaker()() as session:
        from server.super_link.runtime import binding_for

        binding = await binding_for(session, run_id)
        if binding is None:
            raise _error("run_not_bound")
        space = await session.get(sl.SuperLinkSpace, binding.space_id)
        finalization = await session.get(sl.SuperLinkFinalization, run_id)
        run = await session.get(store.Run, run_id)
        research = await session.get(store.Session, run.session_id) if run else None
        if (
            space is None
            or finalization is None
            or finalization.state != "executing"
            or finalization.worker_exited_at is not None
            or run is None
            or run.status not in {"queued", "running"}
            or research is None
            or research.deleted_at is not None
        ):
            raise _error("registration_closed")
        if space.control_state in {"stopping", "stopped"}:
            raise _error("registration_closed")
        if space.paused:
            raise _error("space_paused")
        expected_goal_version = space.goal_version

    # Entry-shape and selection errors are charged too (contracts §7.6): the
    # request reached an authorized Run, so validation happens under its own
    # committed attempt rather than before any accounting exists.
    declaration: str | None = None
    try:
        raw_declaration = payload.get("declaration")
        if not isinstance(raw_declaration, str):
            raise _error("evidence_declaration_invalid")
        declaration = raw_declaration
        note = payload.get("note") or ""
        if not isinstance(note, str):
            raise _error("invalid_selection", field="note")
        selections = payload.get("selections")
        if not isinstance(selections, list):
            raise _error("invalid_selection", field="selections")
        canonical = canonical_request(
            declaration=declaration, note=note, selections=selections
        )
    except CollaborationError as exc:
        attempt_id, _ = await _reserve_attempt(
            run_id,
            package_key=package_key,
            digest=_invalid_digest(payload),
            declaration=declaration,
        )
        await _finish_attempt(attempt_id, "rejected", str(exc))
        raise
    digest = request_digest(canonical)

    # Phase 1b: same-key decision and counters (read-only second pass).
    async with store.get_sessionmaker()() as session:
        existing = await session.scalar(
            select(sl.SuperLinkEvidencePackage).where(
                sl.SuperLinkEvidencePackage.source_run_id == run_id,
                sl.SuperLinkEvidencePackage.package_key == package_key,
            )
        )
        package_count = int(
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkEvidencePackage)
                .where(
                    sl.SuperLinkEvidencePackage.source_run_id == run_id,
                    sl.SuperLinkEvidencePackage.state.in_(["fixed", "registered"]),
                )
            )
            or 0
        )
        used_attempts = int(
            await session.scalar(
                select(sl.SuperLinkPrepareBudget.used_attempts).where(
                    sl.SuperLinkPrepareBudget.run_id == run_id
                )
            )
            or 0
        )
        same_key = existing is not None
        replay = same_key and existing.request_digest == digest
        if same_key and (existing.state != "fixed" or (
            replay and existing.goal_version != expected_goal_version
        )):
            # State, then goal: a package from another goal or a retired package
            # is simply not current, whatever the digest says.
            raise _error("package_not_current")
        if replay:
            assert existing is not None
            # Replay is audited, charged nothing, and reads no sources.
            await _audit_replay(
                run_id,
                package_key=package_key,
                digest=digest,
                declaration=canonical["declaration"],
            )
            return _response_for_row(
                existing, used_attempts=used_attempts, package_count=package_count
            )
        state = await _collect_state(
            session, run_id=run_id, binding=binding, trees=trees, canonical=canonical
        )

    # Phase 1c: charge the attempt in its own committed transaction.
    attempt_id, used_after = await _reserve_attempt(
        run_id,
        package_key=package_key,
        digest=digest,
        declaration=canonical["declaration"],
    )
    if same_key:
        # Same key, different request: reject before any source is read, so the
        # code cannot change if the source file changes afterwards.
        await _finish_attempt(attempt_id, "rejected", "package_key_conflict")
        raise _error("package_key_conflict")
    if package_count >= MAX_PACKAGES_PER_RUN:
        await _finish_attempt(attempt_id, "rejected", "package_limit_exceeded")
        raise _error("package_limit_exceeded")

    # Phase 2: no transaction; file IO must never hold a row lock.
    package_id = uuid.uuid4()
    cancel = threading.Event()
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(
        None,
        functools.partial(
            _pack_and_stage,
            trees=trees,
            package_id=package_id,
            canonical=canonical,
            # The state carries the flag so every source read can abort too.
            state=replace(state, cancel=cancel),
            digests={"package_key": package_key, "request_digest": digest},
            cancel=cancel,
        ),
    )
    try:
        packed = await asyncio.wait_for(asyncio.shield(future), PREPARE_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        # The caller gave up: stop the thread the same way a timeout does, but
        # keep propagating the cancellation rather than reporting a timeout.
        cancel.set()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(asyncio.shield(future), 2)
        _safe_remove_package(trees, package_id)
        future.add_done_callback(lambda _done: _safe_remove_package(trees, package_id))
        await _finish_attempt(attempt_id, "rejected", "prepare_cancelled")
        raise
    except TimeoutError as exc:
        # Cancelling the await does not stop the thread; ask it to abort, give it
        # a short window to unwind, then clean up after it — never before.
        cancel.set()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(asyncio.shield(future), 2)
        _safe_remove_package(trees, package_id)
        future.add_done_callback(lambda _done: _safe_remove_package(trees, package_id))
        await _finish_attempt(attempt_id, "timeout", "prepare_timeout")
        raise _error("prepare_timeout") from exc
    except PrepareCancelled as exc:  # pragma: no cover - only after cancel is set
        _safe_remove_package(trees, package_id)
        await _finish_attempt(attempt_id, "rejected", "prepare_cancelled")
        raise _error("prepare_timeout") from exc
    except CollaborationError as exc:
        _safe_remove_package(trees, package_id)
        await _finish_attempt(attempt_id, "rejected", str(exc))
        raise
    except OSError as exc:
        _safe_remove_package(trees, package_id)
        await _finish_attempt(attempt_id, "failed", "prepare_failed")
        raise _error("prepare_failed") from exc

    # Phase 3: independent transaction; a failure here still costs the attempt.
    try:
        row, replayed = await _persist(
            run_id=run_id,
            package_id=package_id,
            package_key=package_key,
            digest=packed.package_digest,
            request_digest_value=digest,
            declaration=canonical["declaration"],
            canonical=canonical,
            packed=packed,
            attempt_id=attempt_id,
            expected_goal_version=expected_goal_version,
        )
    except CollaborationError as exc:
        _safe_remove_package(trees, package_id)
        await _finish_attempt(attempt_id, "rejected", str(exc))
        raise
    except Exception as exc:  # pragma: no cover - defensive: integrity/DB faults
        _safe_remove_package(trees, package_id)
        await _finish_attempt(attempt_id, "failed", "prepare_failed")
        raise _error("prepare_failed") from exc

    if replayed:
        # A concurrent identical request won the insert; its directory is the
        # authoritative one, so this attempt's copy must not linger.
        _safe_remove_package(trees, package_id)
    return _response_for_row(
        row,
        used_attempts=used_after,
        package_count=max(package_count, 0) + (0 if replayed else 1),
    )


__all__ = [
    "EVIDENCE_CONTRACT_VERSION",
    "MAX_PACKAGES_PER_RUN",
    "MAX_PREPARE_ATTEMPTS_PER_RUN",
    "PREPARE_TIMEOUT_SECONDS",
    "prepare_from_worker",
]
