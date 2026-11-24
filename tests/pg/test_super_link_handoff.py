"""Real PostgreSQL contention and rollback for handoff decisions/receipts."""

import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from server import store
from server.config import get_config
from server.super_link import events, handoff, runtime
from server.super_link import models as sl
from tests.pg.test_super_link_stream import sl_migrated as _sl_migrated
from tests.test_super_link import seed_pair
from tests.test_super_link_handoff_host import correction, revision_args

sl_migrated = _sl_migrated
pytestmark = pytest.mark.pg


async def test_handoff_migration_preserves_unclassified_history(case):
    from server.super_link import management
    from tests.pg.test_super_link_stream import migrate_optional
    from tests.test_super_link import make_run, published

    sessions, uid, pair = case
    binding = await make_run(sessions, uid, pair)
    mid = await published(sessions, binding, pair.single_id)
    migrate_optional("downgrade", "sl_0006_events")
    try:
        migrate_optional("upgrade", "head")
        migrate_optional("upgrade", "head")
        async with sessions() as session:
            assert await session.get(sl.SuperLinkHandoff, binding.run_id) is None
            message = await session.get(sl.SuperLinkMessage, mid)
            assert message.state == "published"
            status = await management.run_status(session, binding.run_id)
            assert status["handoff"]["outcome"] == "legacy_unknown"
    finally:
        migrate_optional("upgrade", "head")


@pytest.fixture
async def case(sl_migrated, pg_clean, monkeypatch):
    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions = store.get_sessionmaker()
    uid, pair = await seed_pair(sessions)
    return sessions, uid, pair


async def test_concurrent_registration_reuses_one_receipt(case):
    sessions, _, pair = case
    mid, _, rid = await correction(case)
    await runtime.prepare(rid, None)
    args = revision_args(pair, mid)
    results = await asyncio.wait_for(
        asyncio.gather(*(runtime.register_from_worker(rid, args) for _ in range(5))), 15
    )
    assert len({r["message_id"] for r in results}) == 1
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, rid)
        assert (row.outcome, row.outcome_version) == ("registered", 2)
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkMessage).where(
            sl.SuperLinkMessage.source_run_id == rid
        )) == 1


async def test_concurrent_identical_decisions_are_idempotent(case):
    sessions, _, _ = case
    _, _, rid = await correction(case)
    await runtime.prepare(rid, None)
    args = dict(kind="ended", decision_key=str(uuid.uuid4()), expected_version=1,
                reason="No new evidence", completed="Reviewed available sources", unresolved="Gap")
    results = await asyncio.wait_for(
        asyncio.gather(*(handoff.resolve_from_worker(rid, args) for _ in range(5))), 15
    )
    assert all(r["status"]["outcome_version"] == 2 for r in results)
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, rid)
        assert (row.outcome, row.outcome_version) == ("ended", 2)


@pytest.mark.parametrize("same_key", [True, False])
async def test_concurrent_handoff_recovery_creates_one_run(case, same_key):
    from server.super_link import management
    from server.super_link.contracts import CollaborationError
    from tests.test_super_link_handoff_host import finish

    sessions, uid, pair = case
    _, _, rid = await correction(case)
    await runtime.prepare(rid, None)
    await finish(sessions, rid)
    assert await runtime.finalize(rid)
    key = uuid.uuid4()
    commands = [management.RecoveryRequest(
        action="handoff_retry", target_id=rid, expected_handoff_version=2,
        idempotency_key=key if same_key else uuid.uuid4(), reason="Concurrent recovery",
    ) for _ in range(4)]
    results = await asyncio.wait_for(asyncio.gather(
        *(management.recover(uid, pair.space_id, command) for command in commands),
        return_exceptions=True,
    ), 15)
    successful = [r for r in results if isinstance(r, dict)]
    assert len(successful) == (4 if same_key else 1)
    assert len({r["run_id"] for r in successful}) == 1
    if not same_key:
        assert all(isinstance(r, dict) or (
            isinstance(r, CollaborationError) and str(r) == "handoff_recovery_exists"
        ) for r in results)
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkHandoff).where(
            sl.SuperLinkHandoff.parent_run_id == rid
        )) == 1


async def test_rolled_back_decision_never_appears_in_snapshot_or_events(case):
    sessions, _, _ = case
    _, _, rid = await correction(case)
    await runtime.prepare(rid, None)
    async with sessions() as session:
        before = await session.scalar(select(func.count()).select_from(sl.SuperLinkEvent))
    async with sessions() as session:
        await handoff.record_decision(session, run_id=rid, payload=dict(
            kind="ended", decision_key=str(uuid.uuid4()), expected_version=1,
            reason="rollback", completed="none", unresolved="all"
        ))
        await events.seal_changes(session)
        await session.rollback()
    async with sessions() as session:
        assert (await handoff.snapshot(session, rid))["status"]["outcome"] == "pending"
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkEvent)) == before


async def test_late_decision_observes_registration_committed_while_waiting(case, monkeypatch):
    from server.super_link.contracts import CollaborationError

    sessions, _, pair = case
    mid, _, rid = await correction(case)
    await runtime.prepare(rid, None)
    read, release = asyncio.Event(), asyncio.Event()
    original = handoff.for_run

    async def delay_decision(session, run_id):
        row = await original(session, run_id)
        if asyncio.current_task().get_name() == "late-decision":
            read.set()
            await release.wait()
        return row

    monkeypatch.setattr(handoff, "for_run", delay_decision)
    decision = asyncio.create_task(handoff.resolve_from_worker(rid, dict(
        kind="ended", decision_key=str(uuid.uuid4()), expected_version=1,
        reason="Late decision", completed="Reviewed", unresolved="none"
    )), name="late-decision")
    try:
        await asyncio.wait_for(read.wait(), 5)
        registered = await runtime.register_from_worker(rid, revision_args(pair, mid))
        release.set()
        with pytest.raises(CollaborationError, match="handoff_terminal_conflict"):
            await asyncio.wait_for(decision, 5)
        async with sessions() as session:
            row = await session.get(sl.SuperLinkHandoff, rid)
            assert row.outcome == "registered"
            assert str(row.message_id) == registered["message_id"]
    finally:
        release.set()
        if not decision.done():
            decision.cancel()
        await asyncio.gather(decision, return_exceptions=True)
