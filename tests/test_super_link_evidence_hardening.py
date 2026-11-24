"""Regressions for the persistence review of 2026-11-24 (8 defect paths).

Each test asserts the *correct* behavior, mirroring the archived probe. The probe
itself asserted the defects, so it would pass only while the bugs existed.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from server import store
from server.super_link import events, prepare, runtime, service, sources
from server.super_link import models as sl
from server.super_link.contracts import (
    CollaborationError,
    EvidencePackageRef,
    PackageDelivery,
    parse_content,
)
from tests.test_super_link_evidence_prepare import (
    _budget,
    _env,
    _prepare,
    _selection,
)


def test_v3_content_round_trips_through_json() -> None:
    content = PackageDelivery(
        body="body",
        declaration="materials_support",
        package=EvidencePackageRef(
            package_id=uuid.uuid4(), package_version=1, package_digest="0" * 64
        ),
    )
    wire = content.model_dump(mode="json")
    assert isinstance(wire["package"]["package_id"], str)
    parsed = parse_content(json.loads(json.dumps(wire)))
    assert parsed == content
    # Strictness elsewhere is untouched: a malformed id is still rejected.
    wire["package"]["package_id"] = "not-a-uuid"
    with pytest.raises(ValidationError):
        parse_content(wire)


async def test_no_material_facts_registers_and_publishes_without_a_package(monkeypatch):
    sessions, _uid, pair, binding, _run_dir = await _env(monkeypatch)
    async with sessions.begin() as session:
        message = await service.register(
            session,
            binding=binding,
            recipient_id=pair.single_id,
            registration_key=uuid.uuid4(),
            content=PackageDelivery(
                body="acknowledged, no material claim", declaration="no_material_facts"
            ),
        )
        await events.seal_changes(session)
    assert message.evidence_declaration == "no_material_facts"

    async with sessions.begin() as session:
        run = await session.get(store.Run, binding.run_id)
        run.status, run.finished_at = "completed", datetime.now(UTC)
        source = await session.get(store.RunContextSource, run.id)
        session.add(
            store.SessionConversation(
                session_id=run.session_id,
                payload=source.native_payload,
                updated_by_run_id=run.id,
            )
        )
    await runtime.witness_exit(binding.run_id, 0)
    async with sessions.begin() as session:
        published = await service.publish(session, binding=binding, message_id=message.id)
        await events.seal_changes(session)
    assert published.state == "published"
    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkEvidence)
                .where(sl.SuperLinkEvidence.message_id == message.id)
            )
            == 0
        )


async def test_declaration_and_package_must_agree(monkeypatch):
    sessions, _uid, pair, binding, _run_dir = await _env(monkeypatch)
    async with sessions.begin() as session:
        with pytest.raises(CollaborationError, match="evidence_package_required"):
            await service.register(
                session,
                binding=binding,
                recipient_id=pair.single_id,
                registration_key=uuid.uuid4(),
                content=PackageDelivery(body="claim", declaration="materials_support"),
            )
        await session.rollback()

    # ``no_material_facts`` may carry an optional package (contracts §4): it is
    # accepted structurally and then resolved like any other package.
    package = EvidencePackageRef(
        package_id=uuid.uuid4(), package_version=1, package_digest="0" * 64
    )
    async with sessions.begin() as session:
        with pytest.raises(CollaborationError, match="package_not_found"):
            await service.register(
                session,
                binding=binding,
                recipient_id=pair.single_id,
                registration_key=uuid.uuid4(),
                content=PackageDelivery(
                    body="no facts", declaration="no_material_facts", package=package
                ),
            )
        await session.rollback()


async def test_disabled_owner_cannot_prepare(monkeypatch):
    sessions, uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    async with sessions.begin() as session:
        owner = await session.get(store.User, uid)
        owner.status = "disabled"
    with pytest.raises(CollaborationError, match="registration_closed"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    assert await _budget(sessions, binding.run_id) == 0


async def test_goal_or_session_change_after_phase_one_blocks_phase_three(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    original = prepare._persist

    async def changed_goal(**kwargs):
        monkeypatch.setattr(prepare, "_persist", original)
        async with sessions.begin() as session:
            space = await session.get(sl.SuperLinkSpace, binding.space_id)
            space.goal_version += 1
        return await original(**kwargs)

    monkeypatch.setattr(prepare, "_persist", changed_goal)
    with pytest.raises(CollaborationError, match="session_not_available"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    async def deleted_session(**kwargs):
        mark = kwargs["expected_goal_version"]
        monkeypatch.setattr(prepare, "_persist", original)
        async with sessions.begin() as session:
            space = await session.get(sl.SuperLinkSpace, binding.space_id)
            # Restore the version so this case isolates the session change.
            space.goal_version = mark
        await _env_delete_session(sessions, binding)
        return await original(**kwargs)

    monkeypatch.setattr(prepare, "_persist", deleted_session)
    with pytest.raises(CollaborationError, match=r"registration_closed|session_not_available"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    async with sessions() as session:
        assert (
            await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidencePackage)) == 0
        )
        # Both failed after phase 1b, so both attempts were charged.
        assert await _budget(sessions, binding.run_id) == 2


async def _env_delete_session(sessions, binding) -> None:
    async with sessions.begin() as session:
        run = await session.get(store.Run, binding.run_id)
        research = await session.get(store.Session, run.session_id)
        research.deleted_at = datetime.now(UTC)


async def test_staging_never_follows_a_parent_symlink(monkeypatch, tmp_path):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    outside = tmp_path / "outside-package-root"
    outside.mkdir()
    scratch = run_dir / "ws" / "outputs" / "scratch"
    scratch.mkdir(exist_ok=True)
    (scratch / "superlink-evidence").symlink_to(outside, target_is_directory=True)

    with pytest.raises(CollaborationError, match="prepare_failed"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    assert list(outside.iterdir()) == []


async def test_corpus_receipt_is_read_from_the_run_not_the_host(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    from plugins.corpus import tool_refs

    ref, raw = tool_refs._encode(
        "ce",
        {
            "doc_id": "doc",
            "locator": {},
            "quote": "revenue grew 12%",
            "source_start": 0,
            "source_end": 16,
        },
    )
    receipt_root = run_dir / "run" / "corpus" / "tool-refs"
    receipt_root.mkdir(parents=True)
    (receipt_root / (ref.split(":")[1] + ".json")).write_bytes(raw)
    assert tool_refs._root() != receipt_root

    selection = _selection(
        ref, source_kind="corpus_receipt", material_type="tool_receipt_fragment", mode="full"
    )
    result = await _prepare(binding, uuid.uuid4(), [selection])
    item = result["items"][0]
    assert item["attests"] == ["tool_receipt"]
    assert item["locator"]["doc_id"] == "doc"


async def test_package_limit_is_enforced_at_the_commit_point(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    for _ in range(prepare.MAX_PACKAGES_PER_RUN - 1):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    original = prepare._persist

    async def interleaved(**kwargs):
        # Another request commits the fourth package between our phase-1 count
        # and our phase-3 insert.
        monkeypatch.setattr(prepare, "_persist", original)
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
        return await original(**kwargs)

    monkeypatch.setattr(prepare, "_persist", interleaved)
    with pytest.raises(CollaborationError, match="package_limit_exceeded"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    async with sessions() as session:
        count = await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidencePackage))
    assert count == prepare.MAX_PACKAGES_PER_RUN


async def test_timeout_aborts_work_and_leaves_no_package(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    release = threading.Event()
    finished = threading.Event()
    original = prepare._pack_and_stage

    def delayed(**kwargs):
        release.wait(2)
        try:
            return original(**kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(prepare, "_pack_and_stage", delayed)
    monkeypatch.setattr(prepare, "PREPARE_TIMEOUT_SECONDS", 0.03)
    try:
        with pytest.raises(CollaborationError, match="prepare_timeout"):
            await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    finally:
        release.set()
        assert await __import__("asyncio").to_thread(finished.wait, 2)

    root = run_dir / "ws" / "outputs" / "scratch" / "superlink-evidence"
    # Neither a manifest nor an empty package directory may survive the timeout.
    assert not root.exists() or list(root.iterdir()) == []
    async with sessions() as session:
        attempts = list(
            await session.scalars(
                select(sl.SuperLinkPrepareAttempt).where(
                    sl.SuperLinkPrepareAttempt.source_run_id == binding.run_id
                )
            )
        )
        assert len(attempts) == 1
        attempt = attempts[0]
        assert (attempt.outcome, attempt.error_code) == ("timeout", "prepare_timeout")
        assert attempt.finished_at is not None
        # The late thread must not commit a package after its attempt was closed.
        assert (
            await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidencePackage)) == 0
        )
    # Phase 1b already committed the charge: a timeout is an attempt, not a refund.
    assert await _budget(sessions, binding.run_id) == 1


async def test_same_key_conflict_reads_no_sources(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    key = uuid.uuid4()
    await _prepare(binding, key, [_selection("report.md")])

    def explode(*args, **kwargs):
        raise AssertionError("a same-key conflict must not read any source")

    monkeypatch.setattr(sources, "_read_run_bytes", explode)
    monkeypatch.setattr(sources, "_read_receipt_bytes", explode)
    monkeypatch.setattr(sources, "load_inherited", explode)
    with pytest.raises(CollaborationError, match="package_key_conflict"):
        await _prepare(binding, key, [_selection("report.md", quote="revenue grew")])
    # And the charge is still exactly one attempt for the conflict.
    assert await _budget(sessions, binding.run_id) == 2


async def test_inherited_manifest_is_read_in_the_bounded_phase(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    history = run_dir / "inputs" / "history" / "oldrun" / "upload"
    history.mkdir(parents=True)
    data = b"raw upload text"
    (history / "beef-notes.txt").write_bytes(data)
    ref = "/inputs/history/oldrun/upload/beef-notes.txt"
    # An oversized manifest can only be rejected inside the phase-2 read, which
    # also proves the read did not happen before the attempt was charged.
    (run_dir / "prior_resources.json").write_bytes(b"{" + b" " * (4 * 1024 * 1024 + 1))

    with pytest.raises(CollaborationError, match="source_too_large"):
        await _prepare(
            binding,
            uuid.uuid4(),
            [
                {
                    "source_kind": "inherited",
                    "ref": ref,
                    "mode": "full",
                    "material_type": "original",
                    "supports": "原文",
                }
            ],
        )
    assert await _budget(sessions, binding.run_id) == 1


async def _register_package(sessions, binding, recipient_id, prepared):
    """Register one v3 message backed by the package the host fixed earlier."""
    async with sessions.begin() as session:
        row = await service.register(
            session,
            binding=binding,
            recipient_id=recipient_id,
            registration_key=uuid.uuid4(),
            content=PackageDelivery(
                body="收入同比增长 12%。",
                declaration="materials_support",
                package=EvidencePackageRef(
                    package_id=uuid.UUID(prepared["package_id"]),
                    package_version=prepared["package_version"],
                    package_digest=prepared["package_digest"],
                ),
            ),
        )
        await events.seal_changes(session)
        return row.id


async def _facts(sessions, message_id, package_id):
    """Everything a closed window must leave exactly as it was."""
    async with sessions() as session:
        package = await session.get(sl.SuperLinkEvidencePackage, package_id)
        message = await session.get(sl.SuperLinkMessage, message_id)
        return {
            "messages": await session.scalar(select(func.count()).select_from(sl.SuperLinkMessage)),
            "evidence": await session.scalar(
                select(func.count()).select_from(sl.SuperLinkEvidence)
            ),
            "packages": await session.scalar(
                select(func.count()).select_from(sl.SuperLinkEvidencePackage)
            ),
            "package_state": package.state,
            "package_message_id": package.message_id,
            "message_state": message.state,
            "outbox": await session.get(sl.SuperLinkOutbox, message_id),
        }


@pytest.mark.parametrize("closed", ["finalization", "exit_witness", "run_status"])
async def test_registration_closed_keeps_committed_package_and_message(monkeypatch, closed):
    """Each closed precondition rejects, and no committed fact moves."""
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    message_id = await _register_package(sessions, binding, pair.single_id, prepared)
    package_id = uuid.UUID(prepared["package_id"])

    async with sessions.begin() as session:
        final = await session.get(sl.SuperLinkFinalization, binding.run_id)
        if closed == "finalization":
            final.state = "ready"
        elif closed == "exit_witness":
            # Only the witness is missing; the state stays ``executing`` so the
            # earlier state check cannot be what rejects this case.
            final.worker_exited_at = datetime.now(UTC)
        else:
            run = await session.get(store.Run, binding.run_id)
            run.status, run.finished_at = "completed", datetime.now(UTC)

    before = await _facts(sessions, message_id, package_id)
    with pytest.raises(CollaborationError, match="registration_closed"):
        await runtime.register_from_worker(
            binding.run_id,
            {
                "recipient_id": str(pair.single_id),
                "registration_key": str(uuid.uuid4()),
                "content": {
                    "schema_version": 3,
                    "body": "窗口关闭后的一条投递",
                    "declaration": "no_material_facts",
                },
            },
        )

    after = await _facts(sessions, message_id, package_id)
    assert after == before
    assert after["messages"] == 1 and after["packages"] == 1
    assert after["package_state"] == "registered"
    assert after["package_message_id"] == message_id


@pytest.mark.parametrize("control_state", ["stopping", "stopped"])
async def test_wind_down_refuses_registration_and_keeps_committed_facts(monkeypatch, control_state):
    """Wind-down closes the window; it never retracts what was already committed."""
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    message_id = await _register_package(sessions, binding, pair.single_id, prepared)
    package_id = uuid.UUID(prepared["package_id"])

    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, pair.space_id)
        space.control_state = control_state

    before = await _facts(sessions, message_id, package_id)
    with pytest.raises(CollaborationError, match="registration_closed"):
        await runtime.register_from_worker(
            binding.run_id,
            {
                "recipient_id": str(pair.single_id),
                "registration_key": str(uuid.uuid4()),
                "content": {
                    "schema_version": 3,
                    "body": "停止中不应再被登记",
                    "declaration": "no_material_facts",
                },
            },
        )

    after = await _facts(sessions, message_id, package_id)
    assert after == before
    assert after["package_state"] == "registered"
    assert after["package_message_id"] == message_id
    assert after["message_state"] == "registered"


PUBLISH_PRECONDITIONS = {
    "exit_witness": "worker_not_cleanly_exited",
    "run_status": "source_run_not_complete",
    "continuity": "continuity_not_saved",
}


@pytest.mark.parametrize("cause,error", sorted(PUBLISH_PRECONDITIONS.items()))
async def test_wind_down_leaves_each_publication_precondition_independent(
    monkeypatch, cause, error
):
    """A stopped space still cannot publish without all three conditions."""
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    message_id = await _register_package(sessions, binding, pair.single_id, prepared)

    # Every precondition holds first, so each case can break exactly one.
    async with sessions.begin() as session:
        run = await session.get(store.Run, binding.run_id)
        run.status, run.finished_at = "completed", datetime.now(UTC)
        source = await session.get(store.RunContextSource, run.id)
        session.add(
            store.SessionConversation(
                session_id=run.session_id,
                payload=source.native_payload,
                updated_by_run_id=run.id,
            )
        )
    await runtime.witness_exit(binding.run_id, 0)

    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, binding.space_id)
        space.control_state = "stopping"
        if cause == "exit_witness":
            # Only the witness goes missing: ``exit_code`` stays 0 so the exit
            # code clause cannot stand in for the witness check.
            final = await session.get(sl.SuperLinkFinalization, binding.run_id)
            final.worker_exited_at = None
        elif cause == "run_status":
            run = await session.get(store.Run, binding.run_id)
            run.status, run.finished_at = "running", None
        else:
            source = await session.get(store.RunContextSource, binding.run_id)
            await session.delete(source)

    with pytest.raises(CollaborationError, match=error):
        async with sessions.begin() as session:
            await service.publish(session, binding=binding, message_id=message_id)

    async with sessions() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        assert message.state == "registered"
        assert await session.get(sl.SuperLinkOutbox, message_id) is None
        assert await session.get(sl.SuperLinkReceipt, message_id) is None
