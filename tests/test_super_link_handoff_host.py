"""Host-side handoff contract: receipts, decisions, convergence and recovery.

No model, no worker process, no browser: these tests assert that the database
fact, not prose, decides the business outcome.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from plugins.tools.super_link import exchange_channel
from server import store
from server.config import get_config
from server.super_link import coordination, events, handoff, management, runtime, service
from server.super_link import models as sl
from server.super_link.bridge import DeliveryBridge
from server.super_link.contracts import CollaborationError
from tests.test_super_link import make_run, published, seed_pair
from tests.test_super_link_recovery import inspection


@pytest.fixture
async def case(monkeypatch):
    await store.init_db()
    async with store.get_engine().begin() as connection:
        await connection.run_sync(sl.Base.metadata.create_all)
    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions = store.get_sessionmaker()
    uid, pair = await seed_pair(sessions)
    return sessions, uid, pair


async def correction(case, *, verdict="block"):
    """A published delivery judged business-incomplete starts one correction Run."""
    sessions, uid, pair = case
    binding = await make_run(sessions, uid, pair)
    mid = await published(sessions, binding, pair.single_id)
    async with sessions.begin() as session:
        await service.receive(session, mid)
        await events.seal_changes(session)
    await inspection(mid, verdict, "evidence array is empty")
    run_id = await coordination.accept_feedback(mid)
    assert run_id is not None
    return mid, binding, run_id


async def finish(sessions, run_id, *, exit_code=0):
    """Commit the exit witness and the native continuity the finalize path needs."""
    payload = json.dumps({"handoff": "test", "run": str(run_id)})
    digest = hashlib.sha256(payload.encode()).hexdigest()
    async with sessions.begin() as session:
        run = await session.get(store.Run, run_id)
        run.status, run.finished_at = "completed", datetime.now(UTC)
        run.error, run.stopped_by = None, None
        session.add(
            store.RunContextSource(
                run_id=run_id,
                session_id=run.session_id,
                pipeline_id=run.pipeline_id,
                native_payload=payload,
                native_sha256=digest,
            )
        )
        head = await session.get(store.SessionConversation, run.session_id)
        if head is None:
            session.add(
                store.SessionConversation(
                    session_id=run.session_id, payload=payload, updated_by_run_id=run_id
                )
            )
        else:
            head.payload, head.updated_by_run_id = payload, run_id
    await runtime.witness_exit(run_id, exit_code)


def revision_args(pair, mid, body="Revised delivery with dated evidence"):
    return {
        "recipient_id": str(pair.single_id),
        "registration_key": str(uuid.uuid4()),
        "content": {"body": body, "requests_execution": False},
        "revises_message_id": str(mid),
    }


async def test_correction_run_publishes_a_revision_contract(case):
    _, _, pair = case
    mid, _, run_id = await correction(case)
    context = await runtime.prepare(run_id, None)
    assert context["handoff_version"] == 1
    snapshot = await handoff.contract_from_worker(run_id, {})
    contract = snapshot["contract"]
    assert contract["task_kind"] == "feedback"
    assert contract["obligation"] == "resolve_handoff"
    assert contract["expected_relation"] == "revision"
    assert contract["source_message_id"] == str(mid)
    assert contract["review_number"] == 1
    assert contract["recipient_id"] == str(pair.single_id)
    assert snapshot["status"]["outcome"] == "pending"


async def test_registration_commits_outcome_and_receipt_once(case):
    sessions, _, pair = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    args = revision_args(pair, mid)
    first = await runtime.register_from_worker(run_id, args)
    assert first["handoff"] == {"outcome": "registered", "outcome_version": 2}
    # A retried registration after a lost response reuses the same message.
    second = await runtime.register_from_worker(run_id, args)
    assert second["message_id"] == first["message_id"]
    status = await handoff.status_from_worker(run_id, {})
    assert status["status"]["outcome"] == "registered"
    assert status["status"]["receipt"]["revises_message_id"] == str(mid)
    assert status["status"]["receipt"]["source_run_id"] == str(run_id)
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.message_id is not None and row.outcome_version == 2
        count = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkMessage)
            .where(sl.SuperLinkMessage.source_run_id == run_id)
        )
        assert count == 1


async def test_a_non_matching_message_never_satisfies_the_obligation(case):
    sessions, _, pair = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    result = await runtime.register_from_worker(
        run_id,
        {
            "recipient_id": str(pair.single_id),
            "registration_key": str(uuid.uuid4()),
            "content": {"body": "Informational note only", "requests_execution": False},
        },
    )
    assert result["handoff"]["outcome"] == "pending"
    status = await handoff.status_from_worker(run_id, {})
    assert status["status"]["receipt"] is None
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.message_id is None


async def test_wrong_recipient_is_rejected_not_recorded(case):
    sessions, _, pair = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    with pytest.raises(CollaborationError, match="invalid_recipient"):
        await runtime.register_from_worker(
            run_id, {**revision_args(pair, mid), "recipient_id": str(pair.team_id)}
        )
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "pending" and row.message_id is None


async def test_explicit_end_is_persisted_idempotent_and_exclusive(case):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    key = uuid.uuid4()
    payload = {
        "kind": "ended",
        "decision_key": str(key),
        "expected_version": 1,
        "reason": "The original research already answers the goal",
        "completed": "Evidence reviewed and re-dated",
        "unresolved": "No new data became available",
    }
    # A stale version cannot overwrite a newer fact, and writes nothing.
    with pytest.raises(CollaborationError, match="stale_handoff_version"):
        await handoff.resolve_from_worker(run_id, {**payload, "expected_version": 2})
    async with sessions() as session:
        assert (await session.get(sl.SuperLinkHandoff, run_id)).outcome == "pending"
    first = await handoff.resolve_from_worker(run_id, payload)
    assert first["status"]["outcome"] == "ended"
    assert first["status"]["outcome_version"] == 2
    assert first["status"]["decision_key"] == str(key)
    again = await handoff.resolve_from_worker(run_id, payload)
    assert again["status"]["outcome_version"] == 2
    with pytest.raises(CollaborationError, match="decision_key_conflict"):
        await handoff.resolve_from_worker(run_id, {**payload, "decision_key": str(uuid.uuid4())})
    # An ended obligation keeps its decision through the technical finalize path.
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "ended" and row.error_code is None


async def test_registration_after_a_decision_conflicts(case):
    _, _, pair = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await handoff.resolve_from_worker(
        run_id,
        {
            "kind": "objection_recorded",
            "decision_key": str(uuid.uuid4()),
            "expected_version": 1,
            "reason": "The review misread the evidence set",
        },
    )
    with pytest.raises(CollaborationError, match="handoff_terminal_conflict"):
        await runtime.register_from_worker(run_id, revision_args(pair, mid))


async def test_finished_run_without_delivery_settles_missing_once(case):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "missing"
        assert row.error_code == "handoff_not_registered"
        version = row.outcome_version
        final = await session.get(sl.SuperLinkFinalization, run_id)
        assert final.state == "ready"
    # Repeated finalize and the restart sweep add no version, event or retry Run.
    assert await runtime.finalize(run_id) is True
    assert await handoff.settle_pending() == 0
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome_version == version
        changes = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkEvent)
            .where(
                sl.SuperLinkEvent.type == "sl.handoff.changed",
                sl.SuperLinkEvent.run_id == run_id,
            )
        )
        assert changes == 2
        runs = await session.scalar(select(func.count()).select_from(store.Run))
        assert runs == 2  # original + correction; never an automatic retry


async def test_failed_run_keeps_an_explainable_missing_reason(case):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id, exit_code=1)
    assert await runtime.finalize(run_id) is False
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "missing"
        assert row.error_code == "handoff_run_not_complete"
        final = await session.get(sl.SuperLinkFinalization, run_id)
        assert final.state == "failed"


async def test_run_without_a_contract_is_projected_as_undetermined(case):
    sessions, uid, pair = case
    binding = await make_run(sessions, uid, pair)
    async with sessions() as session:
        view = await management.run_status(session, binding.run_id)
        assert view["handoff"]["outcome"] == "legacy_unknown"
        assert view["handoff"]["recoverable"] is False
        assert await session.get(sl.SuperLinkHandoff, binding.run_id) is None


async def test_unsupported_contract_version_blocks_launch(case, monkeypatch):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    monkeypatch.setattr(handoff, "CONTRACT_VERSION", 2)
    with pytest.raises(CollaborationError, match="unknown_contract_version"):
        await runtime.prepare(run_id, None)
    async with sessions() as session:
        # Nothing half-prepared survives the refused launch.
        assert await session.get(sl.SuperLinkFinalization, run_id) is None


async def test_legacy_socket_cannot_reach_handoff_rpcs(case):
    _, _, _ = case
    _, _, run_id = await correction(case)
    bridge = DeliveryBridge(run_id)
    encoded = await bridge.start()
    try:
        connection = json.loads(encoded)
        assert "handoff_version" not in connection
        reply = json.loads(await exchange_channel(connection, "handoff_status", {}))
        assert reply == {"ok": False, "error": "unknown_delivery_operation"}
    finally:
        await bridge.close()


async def test_real_channel_stays_pending_until_the_host_commits(case):
    """Workflow and host agree over the real socket, not over a fake port."""
    from workflows._shared.handoff_channel import load_handoff_channel

    _, _, pair = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    bridge = DeliveryBridge(run_id, handoff_version=1)
    connection = await bridge.start()
    try:
        controller = await load_handoff_channel(connection, run_id=str(run_id), role="team")
        assert controller is not None
        assert controller.contract.expected_relation == "revision"
        assert controller.status.outcome == "pending"
        # The Run may claim success in prose; only the socket answer moves state.
        controller.accept(await controller.port.snapshot())
        assert controller.status.outcome == "pending"
        result = await runtime.register_from_worker(run_id, revision_args(pair, mid))
        assert result["handoff"]["outcome"] == "registered"
        controller.accept(await controller.port.snapshot())
        assert controller.status.outcome == "registered"
        assert controller.resolved is True
    finally:
        await bridge.close()


async def test_handoff_retry_creates_one_bounded_recovery_run(case):
    sessions, uid, pair = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    request = management.RecoveryRequest(
        action="handoff_retry",
        target_id=run_id,
        idempotency_key=uuid.uuid4(),
        reason="Register the revision that never reached the delivery ledger",
    )
    result = await management.recover(uid, pair.space_id, request)
    assert result["outcome"] == "recovery_scheduled"
    new_run = uuid.UUID(result["run_id"])
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, new_run)
        assert row.task_kind == "recovery" and row.recovery_index == 1
        assert (row.root_run_id, row.parent_run_id) == (run_id, run_id)
        assert row.expected_relation == "revision"
        assert row.source_message_id == mid and row.recipient_id == pair.single_id
        assert row.outcome == "pending" and row.message_id is None
    # Same idempotency key replays; a new key cannot open a second recovery Run.
    assert await management.recover(uid, pair.space_id, request) == result
    with pytest.raises(CollaborationError, match="handoff_recovery_exists"):
        await management.recover(
            uid,
            pair.space_id,
            management.RecoveryRequest(
                action="handoff_retry",
                target_id=run_id,
                idempotency_key=uuid.uuid4(),
                reason="Try again with a different key",
            ),
        )


async def test_handoff_retry_respects_pause_and_stop(case):
    sessions, uid, pair = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, pair.space_id)
        space.paused = True
    with pytest.raises(CollaborationError, match="space_not_active"):
        await management.recover(
            uid,
            pair.space_id,
            management.RecoveryRequest(
                action="handoff_retry",
                target_id=run_id,
                idempotency_key=uuid.uuid4(),
                reason="Register despite the pause",
            ),
        )
    async with sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkHandoff)
            .where(sl.SuperLinkHandoff.recovery_index > 0)
        )
        assert count == 0


async def test_missing_handoff_does_not_hold_the_session_queue(case):
    sessions, uid, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    async with sessions.begin() as session:
        correction_run = await session.get(store.Run, run_id)
        later = store.Run(
            session_id=correction_run.session_id,
            user_id=uid,
            status="queued",
            pipeline_id=correction_run.pipeline_id,
            prompt="A later human task in the same session",
            run_dir="unused-test-directory",
        )
        session.add(later)
        await session.flush()
        # Business incompleteness must not freeze the FIFO: only an executing
        # finalization or an earlier queued/running Run may block.
        assert await coordination.fifo_blocked(session, later) is False


async def test_delivery_projection_names_the_unregistered_revision(case):
    sessions, _, _ = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    async with sessions() as session:
        message = await session.get(sl.SuperLinkMessage, mid)
        view = await management.delivery_status(session, message)
        assert view["phase"] == "correction_ended_without_delivery"
        assert view["correction"]["handoff"]["outcome"] == "missing"
        assert view["correction"]["run"]["handoff"]["recoverable"] is True
