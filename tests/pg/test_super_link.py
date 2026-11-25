"""Real PG/Redis recovery tests. Uses a dedicated registered DB and stream only."""

import asyncio
import json
import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from server import store
from server.super_link import events, service, transport
from server.super_link import models as sl
from server.super_link.contracts import DeliveryContent
from tests.test_super_link import make_run, published, registered, seed_pair

pytestmark = pytest.mark.pg


async def test_concurrent_space_control_and_continuation(case, monkeypatch):
    from server.config import get_config
    from server.super_link import controls

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, pair, _ = case
    request = controls.ControlRequest(
        action="pause", idempotency_key=uuid.uuid4(), expected_version=0, reason="Pause once",
    )
    results = await asyncio.gather(*(controls.control(uid, pair.space_id, request) for _ in range(5)))
    assert all(r == results[0] for r in results)
    async with sessions() as session:
        assert (await session.get(sl.SuperLinkSpace, pair.space_id)).control_version == 1
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkRecoveryAction)) == 1
    await controls.control(uid, pair.space_id, controls.ControlRequest(
        action="resume", idempotency_key=uuid.uuid4(), expected_version=1, reason="Resume",
    ))
    continuation = controls.ControlRequest(
        action="continue", idempotency_key=uuid.uuid4(), expected_version=2,
        reason="New evidence", message="Research the new evidence", participant_id=pair.single_id,
    )
    results = await asyncio.gather(*(controls.control(uid, pair.space_id, continuation) for _ in range(5)))
    assert all(r == results[0] for r in results)
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 1
        assert await session.scalar(select(func.count()).select_from(store.Turn)) == 1


async def test_space_control_migration_preserves_pause_and_records(case):
    sessions, _uid, pair, binding = case
    mid = await published(sessions, binding, pair.single_id)
    async with sessions.begin() as session:
        (await session.get(sl.SuperLinkSpace, pair.space_id)).paused = True
    migrate_optional("downgrade", "sl_0004_recovery")
    migrate_optional("upgrade", "head")
    async with sessions() as session:
        space = await session.get(sl.SuperLinkSpace, pair.space_id)
        assert space.paused and space.control_state == "paused" and space.control_version == 0
        assert (await session.get(sl.SuperLinkMessage, mid)).state == "published"


async def test_pause_fences_claimed_dispatch_on_postgres(case, monkeypatch):
    from server.config import get_config
    from tests.test_super_link_controls import test_pause_between_claim_and_submit_holds_dispatch

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, pair, _ = case
    await test_pause_between_claim_and_submit_holds_dispatch((sessions, uid, pair), monkeypatch)


def migrate_optional(*args):
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "server/super_link/alembic.ini", *args],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(scope="session")
def sl_migrated(pg_migrated):
    migrate_optional("upgrade", "head")


@pytest.fixture
async def case(sl_migrated, pg_clean):
    sessions = store.get_sessionmaker()
    uid, pair = await seed_pair(sessions)
    binding = await make_run(sessions, uid, pair)
    return sessions, uid, pair, binding


@pytest.fixture
async def delivery(case):
    url = os.environ.get("SUPER_LINK_TEST_REDIS_URL")
    if not url:
        pytest.skip("Set SUPER_LINK_TEST_REDIS_URL to an isolated test Redis")
    # A fresh namespace is mandatory even on a dedicated test instance.
    client = Redis.from_url(url, decode_responses=False)
    await client.ping()
    worker = transport.Delivery(
        client, case[0], namespace=f"test:super-link:{uuid.uuid4().hex}", reclaim_ms=1
    )
    yield worker
    await client.delete(worker.stream)
    await client.aclose()


async def test_concurrent_create_register_publish_receive_is_idempotent(case):
    sessions, uid, pair, binding = case
    key = uuid.uuid4()

    async def create():
        async with sessions.begin() as session:
            return await service.create_pair(
                session, user_id=uid, creation_key=key, goal="Parallel"
            )

    pairs = await asyncio.gather(*[create() for _ in range(4)])
    assert all(p == pairs[0] for p in pairs)

    async def send():
        return await published(sessions, binding, pair.single_id, registration_key=key)

    ids = await asyncio.gather(*[send() for _ in range(4)])
    assert len(set(ids)) == 1

    async def accept():
        async with sessions.begin() as session:
            await service.receive(session, ids[0])

    await asyncio.gather(*[accept() for _ in range(4)])
    async with sessions() as session:
        for model in (sl.SuperLinkMessage, sl.SuperLinkOutbox, sl.SuperLinkReceipt):
            assert await session.scalar(select(func.count()).select_from(model)) == 1


async def test_redis_roundtrip_after_restart_and_no_auto_run(case, delivery):
    sessions, uid, pair, binding = case
    first = await published(sessions, binding, pair.single_id)
    assert await delivery.relay() == 1
    # Restart consumer and database connections, keeping only persistent state.
    await store.reset_engine()
    sessions = store.get_sessionmaker()
    worker = transport.Delivery(
        delivery.redis, sessions, namespace=delivery.stream.rsplit(":", 1)[0]
    )
    assert await worker.consume() == 1
    async with sessions.begin() as session:
        messages = await service.inbox(session, user_id=uid, participant_id=pair.single_id)
        assert [row.id for row in messages] == [first]
        assert messages[0].content_json["requests_execution"] is False
    reply_binding = await make_run(sessions, uid, pair, role="single")
    reply = await published(
        sessions,
        reply_binding,
        pair.team_id,
        in_reply_to=first,
        content=DeliveryContent(body="Please supplement macro evidence", requests_execution=True),
    )
    assert await worker.relay() == 1
    assert await worker.consume() == 1
    async with sessions.begin() as session:
        messages = await service.inbox(session, user_id=uid, participant_id=pair.team_id)
        assert messages[0].request_id == first and messages[0].id == reply
        assert await session.scalar(select(func.count()).select_from(store.Run)) == 2
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 0


async def test_redis_loss_replays_only_unreceived_records(case, delivery):
    sessions, _, pair, binding = case
    received = await published(sessions, binding, pair.single_id)
    await delivery.relay()
    await delivery.consume()
    pending = await published(sessions, binding, pair.single_id)
    await delivery.relay()
    await delivery.redis.delete(delivery.stream)
    async with sessions.begin() as session:
        (await session.get(sl.SuperLinkOutbox, pending)).notified_at = datetime.now(
            UTC
        ) - timedelta(minutes=5)
    assert await delivery.relay() == 1
    assert await delivery.consume() == 1
    async with sessions() as session:
        assert await session.get(sl.SuperLinkReceipt, received) is not None
        assert await session.get(sl.SuperLinkReceipt, pending) is not None
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkReceipt)) == 2


async def test_ack_loss_reclaims_receipt_without_duplicate(case, delivery, monkeypatch):
    sessions, _, pair, binding = case
    mid = await published(sessions, binding, pair.single_id)
    await delivery.relay()
    original_ack = delivery.redis.xack

    async def lost_ack(*args, **kwargs):
        raise RedisConnectionError("simulated ACK loss")

    monkeypatch.setattr(delivery.redis, "xack", lost_ack)
    with pytest.raises(RedisConnectionError):
        await delivery.consume()
    async with sessions() as session:
        assert await session.get(sl.SuperLinkReceipt, mid) is not None
    monkeypatch.setattr(delivery.redis, "xack", original_ack)
    await asyncio.sleep(0.01)
    worker = transport.Delivery(
        delivery.redis, sessions, namespace=delivery.stream.rsplit(":", 1)[0], reclaim_ms=1
    )
    assert await worker.consume() == 1
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkReceipt)) == 1


async def test_database_failure_does_not_ack_and_recovers(case, delivery, monkeypatch):
    sessions, _, pair, binding = case
    mid = await published(sessions, binding, pair.single_id)
    await delivery.relay()
    original = transport.receive

    async def failed_commit(session, message_id):
        await original(session, message_id)
        raise RuntimeError("simulated transaction abort")

    monkeypatch.setattr(transport, "receive", failed_commit)
    with pytest.raises(RuntimeError):
        await delivery.consume()
    async with sessions() as session:
        assert await session.get(sl.SuperLinkReceipt, mid) is None
        assert (await session.get(sl.SuperLinkOutbox, mid)).state == "pending"
    monkeypatch.setattr(transport, "receive", original)
    await asyncio.sleep(0.01)
    assert await delivery.consume() == 1
    async with sessions() as session:
        assert await session.get(sl.SuperLinkReceipt, mid) is not None


async def test_redis_unavailable_keeps_durable_publication(case, delivery, monkeypatch):
    sessions, _, pair, binding = case
    mid = await published(sessions, binding, pair.single_id)
    original = delivery.redis.xadd

    async def unavailable(*args, **kwargs):
        raise RedisConnectionError("simulated Redis outage")

    monkeypatch.setattr(delivery.redis, "xadd", unavailable)
    with pytest.raises(RedisConnectionError):
        await delivery.relay()
    async with sessions() as session:
        assert (await session.get(sl.SuperLinkMessage, mid)).state == "published"
        assert (await session.get(sl.SuperLinkOutbox, mid)).notified_at is None
        assert (await session.get(store.Run, binding.run_id)).status == "completed"
    monkeypatch.setattr(delivery.redis, "xadd", original)
    assert await delivery.relay() == 1
    assert await delivery.consume() == 1


async def test_unknown_transport_and_poison_do_not_execute_or_block_peer(case, delivery):
    sessions, _, pair, binding = case
    draft = await registered(sessions, binding, pair.single_id)
    poisoned = await published(sessions, binding, pair.single_id)
    good = await published(sessions, binding, pair.single_id)
    async with sessions.begin() as session:
        (await session.get(sl.SuperLinkMessage, poisoned)).content_json = {"schema_version": 999}
    await delivery.ensure()
    await delivery.redis.xadd(delivery.stream, {"id": "not-a-uuid", "body": "run this"})
    await delivery.redis.xadd(delivery.stream, {"id": str(draft)})
    await delivery.redis.xadd(delivery.stream, {"id": str(uuid.uuid4())})
    await delivery.relay()
    await delivery.consume()
    async with sessions() as session:
        assert await session.get(sl.SuperLinkReceipt, draft) is None
        assert (await session.get(sl.SuperLinkOutbox, poisoned)).state == "quarantined"
        assert await session.get(sl.SuperLinkReceipt, good) is not None
        assert await session.scalar(select(func.count()).select_from(store.Run)) == 1


async def test_database_rejects_cross_space_relationship_even_without_service(case):
    sessions, _, pair, binding = case
    _, other = await seed_pair(sessions)
    mid = await registered(sessions, binding, pair.single_id)
    with pytest.raises(IntegrityError):
        async with sessions.begin() as session:
            (await session.get(sl.SuperLinkMessage, mid)).recipient_id = other.single_id
            await session.flush()


async def test_optional_migration_roundtrip_preserves_legacy_data_and_readiness(case, tmp_path):
    from server.readiness import storage_readiness

    sessions, uid, pair, binding = case
    async with sessions() as session:
        legacy_head = await session.scalar(text("SELECT version_num FROM alembic_version"))
    # The test database is guarded by tests/pg/conftest.py, never the business DB.
    migrate_optional("downgrade", "base")
    try:
        assert (await storage_readiness(data_root=tmp_path)).ok
        async with sessions() as session:
            assert await session.get(store.User, uid) is not None
            assert await session.get(store.Session, pair.team_session_id) is not None
            assert (await session.get(store.Run, binding.run_id)).status == "completed"
            assert (
                await session.scalar(text("SELECT version_num FROM alembic_version")) == legacy_head
            )
    finally:
        migrate_optional("upgrade", "head")
    assert (await storage_readiness(data_root=tmp_path)).ok
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkSpace)) == 0
        assert await session.get(store.RunContextSource, binding.run_id) is not None


async def test_inspection_claim_and_execution_acceptance_are_concurrent_safe(
    case, delivery, monkeypatch
):
    from server.config import get_config
    from server.super_link.coordination import Inspection, accept_delivery, inspect_delivery

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, _, pair, binding = case
    mid = await published(
        sessions,
        binding,
        pair.single_id,
        content=DeliveryContent(body="Research", requests_execution=True),
    )
    await delivery.relay()
    await delivery.consume()
    calls = 0

    async def inspector(envelope):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return Inspection(verdict="pass", explanation="Independent test result")

    await asyncio.gather(*[inspect_delivery(mid, inspector, reviewer="pg-test") for _ in range(4)])
    assert calls == 1
    ids = await asyncio.gather(*[accept_delivery(mid) for _ in range(4)])
    assert ids[0] is not None and len(set(ids)) == 1
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkExecution)) == 1
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 1
        assert await session.scalar(select(func.count()).select_from(store.Turn)) == 0


async def test_fifo_concurrent_claims_select_only_oldest(case, monkeypatch):
    from server import dispatch_outbox
    from server.config import get_config

    sessions, uid, pair, _ = case
    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    first = await make_run(sessions, uid, pair, role="single", status="queued", archive=False)
    second = await make_run(sessions, uid, pair, role="single", status="queued", archive=False)
    async with sessions.begin() as session:
        for index, binding in enumerate((first, second)):
            row = await session.get(store.Run, binding.run_id)
            row.created_at = datetime.now(UTC) + timedelta(seconds=index)
            await dispatch_outbox.enqueue(
                session,
                run_id=row.id,
                user_id=uid,
                research_id=row.session_id,
                session_key=str(row.session_id),
                prompt="queued task",
            )
        await events.seal_changes(session)

    async def claim():
        async with sessions.begin() as session:
            return [row.run_id for row in await dispatch_outbox.claim_due(session)]

    batches = await asyncio.gather(*[claim() for _ in range(4)])
    assert [rid for batch in batches for rid in batch] == [first.run_id]


@pytest.mark.parametrize(
    "scenario",
    [
        "preinspection_poison_batch_does_not_starve_other_space",
        "fifty_held_admissions_cannot_starve_another_space",
        "archive_surviving_cas_conflict_cannot_publish_or_release_fifo",
        "informational_inbox_is_reviewed_private_and_frozen_per_run",
    ],
)
async def test_reliability_boundaries_on_postgres(case, monkeypatch, scenario):
    from server.config import get_config
    from tests import test_super_link_reliability as regression

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, pair, _ = case
    check = getattr(regression, "test_" + scenario)
    kwargs = {"monkeypatch": monkeypatch} if scenario.startswith("preinspection") else {}
    await check((sessions, uid, pair), **kwargs)


async def test_reliability_migration_preserves_existing_deliveries(case):
    sessions, _, pair, binding = case
    mid = await published(sessions, binding, pair.single_id)
    migrate_optional("downgrade", "sl_0002_runtime")
    try:
        async with sessions() as session:
            assert (
                await session.scalar(
                    select(sl.SuperLinkMessage.state).where(sl.SuperLinkMessage.id == mid)
                )
                == "published"
            )
            assert await session.get(store.RunContextSource, binding.run_id) is not None
    finally:
        migrate_optional("upgrade", "head")
    async with sessions() as session:
        assert (await session.get(sl.SuperLinkMessage, mid)).state == "published"
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkInboxAccess)) == 0


async def test_concurrent_correction_and_budget_recovery_are_exactly_once(case, monkeypatch):
    from server.config import get_config
    from server.super_link import coordination, management

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, pair, binding = case
    mid = await published(sessions, binding, pair.single_id)
    async with sessions.begin() as session:
        await service.receive(session, mid)
        await events.seal_changes(session)

    async def inspector(envelope):
        return coordination.Inspection(verdict="block", explanation="Evidence missing")

    await coordination.inspect_delivery(mid, inspector, reviewer="pg-test")
    ids = await asyncio.gather(*[coordination.accept_feedback(mid) for _ in range(4)])
    assert ids[0] is not None and len(set(ids)) == 1
    command = management.RecoveryRequest(
        action="extend_budget",
        idempotency_key=uuid.uuid4(),
        reason="Reviewed capacity",
        additional_runs=2,
    )
    results = await asyncio.gather(
        *[management.recover(uid, pair.space_id, command) for _ in range(4)]
    )
    assert all(result == results[0] for result in results)
    assert results[0]["limit"] == get_config().super_link_max_automatic_runs + 2
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkFeedback)) == 1
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 1
        assert (
            await session.scalar(select(func.count()).select_from(sl.SuperLinkRecoveryAction)) == 1
        )


async def test_recovery_migration_preserves_old_inspection_without_inventing_inputs(case):
    sessions, _, pair, binding = case
    mid = await published(sessions, binding, pair.single_id)
    async with sessions.begin() as session:
        message = await session.get(sl.SuperLinkMessage, mid)
        session.add(
            sl.SuperLinkReview(
                message_id=mid,
                content_sha256=message.content_sha256,
                goal_version=message.goal_version,
                verdict="block",
                explanation="Original missing evidence",
                reviewer="legacy-reviewer",
            )
        )
    migrate_optional("downgrade", "sl_0003_reliability")
    migrate_optional("upgrade", "head")
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, mid)
        attempt = await session.get(sl.SuperLinkReviewAttempt, (mid, 1))
        assert review.verdict == attempt.verdict == "block"
        assert review.failure_kind == "business" and review.attempt_count == 1
        assert attempt.explanation == "Original missing evidence"
        assert attempt.input_json == {} and attempt.model_snapshot is None
        assert (await session.get(sl.SuperLinkMessage, mid)).state == "published"


async def test_expired_inspection_reply_is_fenced_on_postgres(case, monkeypatch):
    from server.config import get_config
    from tests.test_super_link_recovery import test_expired_inspection_lease_fences_late_model_reply

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, pair, _ = case
    await test_expired_inspection_lease_fences_late_model_reply((sessions, uid, pair))


async def test_abandonment_serializes_with_native_ingestion(case, monkeypatch):
    from server.config import get_config
    from server.super_link import management, runtime

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, pair, _ = case
    bound = await make_run(sessions, uid, pair, status="running", archive=False)
    await runtime.prepare(bound.run_id, None)
    async with sessions.begin() as session:
        (await session.get(store.Run, bound.run_id)).status = "completed"
    await runtime.witness_exit(bound.run_id, 0)
    command = management.RecoveryRequest(
        action="abandon_finalization",
        target_id=bound.run_id,
        idempotency_key=uuid.uuid4(),
        reason="Abandon incomplete source",
    )
    async with runtime.continuity_guard(bound.run_id) as writable:
        assert writable
        abandoning = asyncio.create_task(management.recover(uid, pair.space_id, command))
        await asyncio.sleep(0.05)
        assert not abandoning.done()
        await store.upsert_session_conversation(
            session_id=pair.team_session_id,
            run_id=bound.run_id,
            payload="Original native memory",
            pipeline_id="agent_team",
        )
    result = await asyncio.wait_for(abandoning, 3)
    assert result["outcome"] == "abandoned_not_published"
    async with runtime.continuity_guard(bound.run_id) as writable:
        assert not writable


async def test_concurrent_web_creation_starts_exactly_one_initial_run(case, monkeypatch):
    from server.config import get_config
    from server.routes import super_link as routes

    sessions, uid, _, _ = case
    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    monkeypatch.setattr(get_config(), "agent_team_enabled", True)
    monkeypatch.setattr(get_config(), "sandbox_backend", "bwrap")
    monkeypatch.setattr(routes, "probe_data_root", lambda: None)
    async with sessions() as session:
        user = await session.get(store.User, uid)
    request = routes.CreateSpaceRequest(creation_key=uuid.uuid4(), goal="Latest reports")
    results = await asyncio.gather(*[routes.create_space(request, user) for _ in range(4)])
    assert all(r == results[0] for r in results)
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 1
        assert await session.scalar(select(func.count()).select_from(store.Turn)) == 1
        assert len(await store.list_sessions(user_id=uid, ordinary_only=True)) == 0


# — 任务 04：额度并发、重启持久性与预算目标绑定 ————————————————————————
#
# Harness: this module is the **registered test database** entry
# (``PG_INTEGRATION=1`` + ``SERVER_DATABASE_URL`` + ``PG_BUSINESS_TEST_DB``), not
# the disposable ``SL_TEST_PG_URL`` evidence harness in
# ``tests/test_super_link_evidence_pg.py``. The two must not be mixed: that one
# drops ``public`` and rebuilds the schema, this one truncates a migrated DB.

#: Reads the persisted chain and its dispatch through a *separate process*. The
#: reader imports nothing from ``server``: it opens the DSN it is handed, so no
#: in-process identity map, connection or cached engine can be mistaken for
#: persisted state.
_RESTART_READER = r"""
import asyncio
import json
import os
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def _iso(value):
    return None if value is None else value.isoformat()


async def main() -> None:
    engine = create_async_engine(os.environ["SL_RESTART_DSN"])
    try:
        async with engine.connect() as connection:
            chain = (
                await connection.execute(
                    text(
                        "SELECT revisions, no_progress_streak, halted_reason, halted_at, "
                        "correction_credits, resumed_at "
                        "FROM super_link_correction_chains "
                        "WHERE space_id = :space AND root_message_id = :root"
                    ),
                    {"space": sys.argv[1], "root": sys.argv[2]},
                )
            ).mappings().one()
            feedback = (
                await connection.execute(
                    text(
                        "SELECT run_id, held, error_code FROM super_link_feedback "
                        "WHERE message_id = :message"
                    ),
                    {"message": sys.argv[3]},
                )
            ).mappings().one()
            runs = (
                await connection.execute(
                    text("SELECT count(*) FROM runs WHERE id = :run"),
                    {"run": feedback["run_id"]},
                )
            ).scalar_one()
            outbox = (
                await connection.execute(
                    text("SELECT count(*) FROM run_dispatch_outbox WHERE run_id = :run"),
                    {"run": feedback["run_id"]},
                )
            ).scalar_one()
        print(
            json.dumps(
                {
                    "revisions": chain["revisions"],
                    "no_progress_streak": chain["no_progress_streak"],
                    "halted_reason": chain["halted_reason"],
                    "halted_at": _iso(chain["halted_at"]),
                    "correction_credits": chain["correction_credits"],
                    "resumed_at": _iso(chain["resumed_at"]),
                    "feedback_run_id": str(feedback["run_id"]),
                    "feedback_held": feedback["held"],
                    "feedback_error": feedback["error_code"],
                    "runs": runs,
                    "outbox": outbox,
                }
            )
        )
    finally:
        await engine.dispose()


asyncio.run(main())
"""

#: Reads every stored attempt snapshot of one message, again from a new process.
_ATTEMPT_READER = r"""
import asyncio
import json
import os
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def _snapshot(value):
    return json.loads(value) if isinstance(value, str) else value


async def main() -> None:
    engine = create_async_engine(os.environ["SL_RESTART_DSN"])
    try:
        async with engine.connect() as connection:
            rows = (
                await connection.execute(
                    text(
                        "SELECT number, model_snapshot FROM super_link_review_attempts "
                        "WHERE message_id = :message ORDER BY number"
                    ),
                    {"message": sys.argv[1]},
                )
            ).mappings().all()
        print(json.dumps({str(row["number"]): _snapshot(row["model_snapshot"]) for row in rows}))
    finally:
        await engine.dispose()


asyncio.run(main())
"""


def _read_in_new_process(script: str, *args: str) -> dict:
    from server.config import get_config

    result = subprocess.run(
        [sys.executable, "-c", script, *args],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "SL_RESTART_DSN": get_config().database_url},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


async def test_concurrent_credit_consumption_queues_exactly_one_run(case, monkeypatch):
    """Four independent sessions race for one chain, one credit and one feedback."""
    from server.config import get_config
    from server.super_link import coordination
    from tests.test_super_link_correction_chain import (
        _delivered,
        _grant,
        _issues,
        _patch_chain,
    )

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    # The registered-DB fixture does not pin a reviewer capacity (that pin lives
    # in ``tests/conftest.py`` for the SQLite suite); declare one explicitly.
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 229_376)
    sessions, uid, pair, _binding = case
    triple = (sessions, uid, pair)

    _b, message_id = await _delivered(triple, issues=_issues("毛利率口径"))
    await _patch_chain(
        triple,
        message_id,
        revisions=3,
        halted_reason="limit",
        halted_at=datetime.now(UTC),
    )
    await _grant(triple, message_id)

    # Each call opens its own session, so these are four real database
    # transactions contending for the same space row lock.
    results = await asyncio.gather(*[coordination.accept_feedback(message_id) for _ in range(4)])

    assert len(set(results)) == 1 and results[0] is not None
    run_id = results[0]
    async with sessions() as session:
        chain = await session.get(sl.SuperLinkCorrectionChain, (pair.space_id, message_id))
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        runs = await session.scalar(
            select(func.count()).select_from(store.Run).where(store.Run.id == run_id)
        )
        outbox = await session.scalar(
            select(func.count())
            .select_from(store.RunDispatch)
            .where(store.RunDispatch.run_id == run_id)
        )
        assert (runs, outbox) == (1, 1)
        assert (feedback.run_id, feedback.held) == (run_id, False)
        # One credit buys exactly one dispatch: revisions move once, the credit
        # is spent once, and the threshold history is not rewritten.
        assert (chain.correction_credits, chain.revisions) == (0, 4)
        assert (chain.halted_reason, chain.halted_at) == (None, None)
        assert chain.resumed_at is not None
        resumed = chain.resumed_at

    # A replay returns the queued Run and must not refresh the resume stamp.
    await asyncio.sleep(0.05)
    assert await coordination.accept_feedback(message_id) == run_id
    async with sessions() as session:
        chain = await session.get(sl.SuperLinkCorrectionChain, (pair.space_id, message_id))
        assert chain.resumed_at == resumed
        assert (chain.correction_credits, chain.revisions) == (0, 4)


async def test_a_failed_enqueue_refunds_the_credit_on_postgres(case, monkeypatch):
    """A rollback inside the dispatch transaction leaves the credit available."""
    from server.config import get_config
    from server.super_link import coordination
    from tests.test_super_link_correction_chain import (
        _delivered,
        _grant,
        _issues,
        _patch_chain,
    )

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 229_376)
    sessions, uid, pair, _binding = case
    triple = (sessions, uid, pair)

    _b, message_id = await _delivered(triple, issues=_issues("毛利率口径"))
    await _patch_chain(triple, message_id, revisions=3, halted_reason="limit")
    await _grant(triple, message_id)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(coordination, "enqueue_automatic", boom)
    with pytest.raises(RuntimeError, match="queue unavailable"):
        await coordination.accept_feedback(message_id)

    async with sessions() as session:
        chain = await session.get(sl.SuperLinkCorrectionChain, (pair.space_id, message_id))
        # Same transaction: nothing was charged, the credit survived, the halt
        # history and the resume stamp are untouched, and no row was left behind.
        assert (chain.correction_credits, chain.revisions, chain.halted_reason) == (1, 3, "limit")
        assert chain.resumed_at is None
        assert await session.get(sl.SuperLinkFeedback, message_id) is None
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 0


async def test_chain_state_and_gate_survive_a_process_restart(case, monkeypatch):
    """Cross-process read of persisted state; the rebuilt gate still refuses.

    The child process only reads the database. This proves persistence and the
    gate's behaviour after a fresh connection — **not** that a restarted API or
    Worker resumes correctly; that recovery belongs to task 06.
    """
    from server.config import get_config
    from server.super_link import coordination
    from server.super_link.contracts import CollaborationError
    from tests.test_super_link_correction_chain import (
        _delivered,
        _grant,
        _issues,
        _patch_chain,
    )

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 229_376)
    sessions, uid, pair, _binding = case
    triple = (sessions, uid, pair)

    _b, message_id = await _delivered(triple, issues=_issues("毛利率口径"))
    await _patch_chain(
        triple,
        message_id,
        revisions=3,
        halted_reason="limit",
        halted_at=datetime.now(UTC),
    )
    await _grant(triple, message_id)
    run_id = await coordination.accept_feedback(message_id)
    assert run_id is not None

    # Close the pool first: the reader below runs in another process, so what it
    # reports cannot come from this process's sessions or identity map.
    await store.reset_engine()
    state = _read_in_new_process(
        _RESTART_READER,
        str(pair.space_id),
        str(message_id),
        str(message_id),
    )

    assert state["revisions"] == 4
    assert state["no_progress_streak"] == 0
    assert state["halted_reason"] is None
    assert state["halted_at"] is None
    assert state["correction_credits"] == 0
    assert state["resumed_at"] is not None
    assert state["feedback_run_id"] == str(run_id)
    assert (state["feedback_held"], state["feedback_error"]) == (False, None)
    assert (state["runs"], state["outbox"]) == (1, 1)

    # The restored fields are the gate's input, not just a display: the next
    # correction in this chain is refused because revisions >= 3 and the credit
    # is spent. This runs after the restart, so the refusal reads persisted state.
    sessions = store.get_sessionmaker()
    rebuilt = (sessions, uid, pair)
    _b2, revision = await _delivered(rebuilt, revises=message_id, issues=_issues("毛利率口径"))
    with pytest.raises(CollaborationError, match="correction_chain_halted"):
        await coordination.accept_feedback(revision)
    async with sessions() as session:
        # Still exactly the one dispatch the credit bought.
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 1


async def test_a_config_change_within_one_attempt_is_refused(case, monkeypatch):
    """Same attempt: a smaller budget after measurement is a refusal, not a retarget."""
    from server.config import get_config
    from server.super_link import coordination, worker
    from tests.test_super_link_correction_chain import _pending

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, _pair, _binding = case
    triple = (sessions, uid, _pair)
    created = await store.create_llm_config(
        user_id=uid,
        name="pg-large",
        base_url="http://127.0.0.1:8080/v1",
        model="pg-large-reviewer",
        api_key="sk-pg-large",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    _b, message_id = await _pending(triple, body="Research")

    def _must_not_call(**_kwargs):
        raise AssertionError("a drifted attempt must not reach any model")

    monkeypatch.setattr(worker, "AsyncOpenAI", _must_not_call)

    async def inspector(envelope):
        # The probe: the budgeted config shrinks after the measurement, before send.
        await store.update_llm_config(
            user_id=uid,
            config_id=uuid.UUID(created["id"]),
            params={"max_input_tokens": 10_000},
        )
        return await worker.model_inspection(uid, envelope)

    await coordination.inspect_delivery(message_id, inspector, reviewer="pg-bound")

    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "configuration")
        assert review.explanation == "inspector_target_changed"
        attempt = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        # The snapshot still describes the config the budget was measured for.
        assert attempt.model_snapshot["model"] == "pg-large-reviewer"
        assert attempt.model_snapshot["review_input"]["budget_tokens"] == 192_000


async def test_a_new_attempt_after_a_restart_re_resolves_the_config(case, monkeypatch):
    """New attempt: re-resolve and re-measure; the old snapshot stays on disk."""
    from server.config import get_config
    from server.super_link import coordination
    from tests.test_super_link_correction_chain import _pending

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    sessions, uid, _pair, _binding = case
    triple = (sessions, uid, _pair)
    created = await store.create_llm_config(
        user_id=uid,
        name="pg-large",
        base_url="http://127.0.0.1:8080/v1",
        model="pg-large-reviewer",
        api_key="sk-pg-large",
        params={"max_input_tokens": 200_000},
        is_default=True,
    )
    _b, message_id = await _pending(triple, body="Research")

    async def failing(envelope):
        raise RuntimeError("provider down")

    await coordination.inspect_delivery(message_id, failing, reviewer="pg-attempt-1")
    async with sessions.begin() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert (review.verdict, review.failure_kind) == ("incomplete", "technical")
        # The backoff is not what this test is about; make the retry due.
        review.retry_at = None
        first = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        assert first.model_snapshot["review_input"]["budget_tokens"] == 192_000

    await store.update_llm_config(
        user_id=uid,
        config_id=uuid.UUID(created["id"]),
        model="pg-small-reviewer",
        params={"max_input_tokens": 20_000},
    )
    await store.reset_engine()

    # Attempt 1's snapshot is persisted, not remembered.
    stored = _read_in_new_process(_ATTEMPT_READER, str(message_id))
    assert stored["1"]["model"] == "pg-large-reviewer"
    assert stored["1"]["review_input"]["budget_tokens"] == 192_000

    async def passing(envelope):
        return {"verdict": "pass", "explanation": "材料与正文一致"}

    await coordination.inspect_delivery(message_id, passing, reviewer="pg-attempt-2")

    sessions = store.get_sessionmaker()
    async with sessions() as session:
        second = await session.get(sl.SuperLinkReviewAttempt, (message_id, 2))
        assert second is not None
        # A new attempt re-resolves the current config and re-measures it...
        assert second.model_snapshot["model"] == "pg-small-reviewer"
        assert second.model_snapshot["review_input"]["budget_tokens"] == 12_000
        # ...while the earlier attempt keeps the budget it was admitted on.
        preserved = await session.get(sl.SuperLinkReviewAttempt, (message_id, 1))
        assert preserved.model_snapshot["review_input"]["budget_tokens"] == 192_000


# — 任务 04：独立迁移链与 sl_0010 存量升级 ————————————————————————


async def test_the_optional_chain_head_is_sl_0010_in_this_harness(case):
    """The harness must advance the Super-link chain, not only the main one.

    ``pg_migrated`` runs ``server/alembic.ini``; the optional schema has its own
    version table and its own chain (``server/super_link/alembic.ini``), so a
    main-chain head says nothing about ``sl_0010``.
    """
    sessions, _uid, _pair, _binding = case
    async with sessions() as session:
        optional = await session.scalar(text("SELECT version_num FROM super_link_alembic_version"))
        main = await session.scalar(text("SELECT version_num FROM alembic_version"))
        has_column = await session.scalar(
            text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'super_link_correction_chains' "
                "AND column_name = 'resumed_at'"
            )
        )

    assert optional == "sl_0010_correction_resume"
    assert has_column == 1
    # Both chains exist side by side; neither stands in for the other.
    assert main


async def test_sl_0010_upgrades_existing_chain_rows_in_place(case, monkeypatch):
    """An ``sl_0009`` deployment's rows survive the upgrade and gain no resume."""
    from server.config import get_config
    from server.super_link import coordination
    from tests.test_super_link_correction_chain import (
        _delivered,
        _grant,
        _issues,
        _patch_chain,
    )

    monkeypatch.setattr(get_config(), "super_link_enabled", True)
    monkeypatch.setattr(get_config(), "super_link_inspector_max_input_tokens", 229_376)
    sessions, uid, pair, _binding = case
    triple = (sessions, uid, pair)

    _b, message_id = await _delivered(triple, issues=_issues("毛利率口径"))
    await _patch_chain(
        triple,
        message_id,
        revisions=2,
        no_progress_streak=1,
        halted_reason="no_progress",
    )

    migrate_optional("downgrade", "sl_0009_run_evidence_version")
    try:
        async with sessions() as session:
            version = await session.scalar(
                text("SELECT version_num FROM super_link_alembic_version")
            )
            columns = await session.scalar(
                text(
                    "SELECT count(*) FROM information_schema.columns "
                    "WHERE table_name = 'super_link_correction_chains' "
                    "AND column_name = 'resumed_at'"
                )
            )
            # The row as an sl_0009 deployment has it: no column, data intact.
            row = (
                await session.execute(
                    text(
                        "SELECT revisions, no_progress_streak, halted_reason "
                        "FROM super_link_correction_chains WHERE root_message_id = :mid"
                    ),
                    {"mid": message_id},
                )
            ).one()
        assert version == "sl_0009_run_evidence_version"
        assert columns == 0
        assert tuple(row) == (2, 1, "no_progress")
    finally:
        migrate_optional("upgrade", "head")

    async with sessions() as session:
        assert (
            await session.scalar(text("SELECT version_num FROM super_link_alembic_version"))
            == "sl_0010_correction_resume"
        )
        chain = await session.get(sl.SuperLinkCorrectionChain, (pair.space_id, message_id))
        assert chain is not None
        assert (chain.revisions, chain.no_progress_streak, chain.halted_reason) == (
            2,
            1,
            "no_progress",
        )
        # A new nullable column never fabricates a resume for an existing chain.
        assert chain.resumed_at is None

    # The upgraded column is live: a real credit consumption writes it.
    await _patch_chain(triple, message_id, revisions=3, halted_reason="limit")
    await _grant(triple, message_id)
    assert await coordination.accept_feedback(message_id) is not None
    async with sessions() as session:
        chain = await session.get(sl.SuperLinkCorrectionChain, (pair.space_id, message_id))
        assert (chain.correction_credits, chain.revisions) == (0, 4)
        assert chain.resumed_at is not None


