"""Task 02 proofs that need real PostgreSQL row locks.

Only run when ``SL_TEST_PG_URL`` points at a **disposable** database whose name
contains ``sl_evidence_test``: the fixture drops the public schema. SQLite cannot
show that two concurrent reservations serialise, that a phase-1b commit survives
a phase-3 rollback, or that ``sl_0008`` upgrades an existing schema in place.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, inspect, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from server import store
from server.config import get_config
from server.super_link import events, gc, prepare, runtime, service
from server.super_link import models as sl
from server.super_link.contracts import (
    CollaborationError,
    EvidencePackageRef,
    PackageDelivery,
)
from tests.test_super_link import make_run, seed_pair

PG_URL = os.environ.get("SL_TEST_PG_URL", "")
pytestmark = pytest.mark.skipif(
    not PG_URL or "sl_evidence_test" not in PG_URL,
    reason="set SL_TEST_PG_URL to a disposable database containing 'sl_evidence_test'",
)

ALEMBIC = Path(__file__).resolve().parents[1] / "server" / "super_link" / "alembic"


async def _reset_database(url: str) -> None:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public"))
    finally:
        await engine.dispose()


@pytest.fixture
async def pg(monkeypatch):
    assert "sl_evidence_test" in PG_URL
    cfg = get_config()
    monkeypatch.setattr(cfg, "database_url", PG_URL)
    monkeypatch.setattr(cfg, "super_link_enabled", True)
    monkeypatch.setattr(cfg, "super_link_evidence_contract", 3)
    await _reset_database(PG_URL)
    await store.reset_engine()
    await store.init_db()
    async with store.get_engine().begin() as connection:
        await connection.run_sync(sl.Base.metadata.create_all)
    yield cfg
    await store.reset_engine()


async def _case(pg):
    sessions = store.get_sessionmaker()
    uid, pair = await seed_pair(sessions)
    binding = await make_run(sessions, uid, pair, status="running")
    await runtime.prepare(binding.run_id, None)
    from server.config import run_dir_for

    run_dir = run_dir_for(binding.run_id.hex)
    (run_dir / "ws" / "outputs").mkdir(parents=True, exist_ok=True)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    return sessions, uid, pair, binding


def _payload(key, quote="revenue grew 12%"):
    return {
        "package_key": str(key),
        "declaration": "materials_support",
        "selections": [
            {
                "source_kind": "output",
                "ref": "report.md",
                "mode": "quote",
                "quote": quote,
                "material_type": "excerpt",
                "supports": "收入同比",
            }
        ],
        "note": "",
    }


async def _set_used(sessions, run_id, used):
    async with sessions.begin() as session:
        row = await session.get(sl.SuperLinkPrepareBudget, run_id)
        if row is None:
            session.add(sl.SuperLinkPrepareBudget(run_id=run_id, used_attempts=used))
        else:
            row.used_attempts = used


async def test_concurrent_reservations_never_exceed_the_ceiling(pg):
    sessions, _uid, _pair, binding = await _case(pg)
    await _set_used(sessions, binding.run_id, prepare.MAX_PREPARE_ATTEMPTS_PER_RUN - 1)

    async def reserve():
        return await prepare._reserve_attempt(
            binding.run_id,
            package_key=uuid.uuid4(),
            digest="a" * 64,
            declaration="materials_support",
        )

    results = await asyncio.gather(reserve(), reserve(), return_exceptions=True)
    successes = [item for item in results if not isinstance(item, BaseException)]
    failures = [item for item in results if isinstance(item, BaseException)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], CollaborationError)
    assert str(failures[0]) == "prepare_budget_exhausted"
    async with sessions() as session:
        used = await session.scalar(
            text(
                "SELECT used_attempts FROM super_link_evidence_prepare_budget WHERE run_id = :run"
            ),
            {"run": binding.run_id},
        )
    assert used == prepare.MAX_PREPARE_ATTEMPTS_PER_RUN


async def test_attempt_charge_survives_packing_failure(pg, monkeypatch):
    sessions, _uid, _pair, binding = await _case(pg)

    def boom(**kwargs):
        raise OSError("disk gone")

    monkeypatch.setattr(prepare, "_pack_and_stage", boom)
    with pytest.raises(CollaborationError, match="prepare_failed"):
        await runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4()))

    async with sessions() as session:
        used = await session.get(sl.SuperLinkPrepareBudget, binding.run_id)
        assert used is not None and used.used_attempts == 1
        attempt = await session.scalar(
            select(sl.SuperLinkPrepareAttempt).where(
                sl.SuperLinkPrepareAttempt.source_run_id == binding.run_id
            )
        )
        # The failure is recorded, but the credit is not refunded.
        assert attempt is not None and attempt.outcome == "failed"
        assert attempt.finished_at is not None


async def test_phase_three_rollback_keeps_the_charge_and_leaves_no_row(pg, monkeypatch):
    sessions, _uid, _pair, binding = await _case(pg)
    from server.super_link import events

    async def refuse(*args, **kwargs):
        raise CollaborationError("change_key_conflict")

    monkeypatch.setattr(events, "stage_for_space", refuse)
    with pytest.raises(CollaborationError, match="change_key_conflict"):
        await runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4()))

    async with sessions() as session:
        used = await session.get(sl.SuperLinkPrepareBudget, binding.run_id)
        assert used is not None and used.used_attempts == 1
        packages = await session.scalar(
            select(func.count()).select_from(sl.SuperLinkEvidencePackage)
        )
        assert packages == 0
        attempt = await session.scalar(
            select(sl.SuperLinkPrepareAttempt).where(
                sl.SuperLinkPrepareAttempt.source_run_id == binding.run_id
            )
        )
        assert attempt is not None and attempt.outcome == "rejected"
    evidence_root = Path(get_config().runs_root) / binding.run_id.hex / "ws" / "outputs" / "scratch"
    root = evidence_root / "superlink-evidence"
    assert not root.exists() or list(root.iterdir()) == []


async def test_crashed_reservation_is_auditable_after_restart(pg):
    sessions, _uid, _pair, binding = await _case(pg)
    attempt_id, used = await prepare._reserve_attempt(
        binding.run_id,
        package_key=uuid.uuid4(),
        digest="b" * 64,
        declaration="materials_support",
    )
    assert used == 1
    # A restarted process opens a brand-new session: the committed reservation is
    # still there, open, and the credit is spent.
    await store.reset_engine()
    sessions = store.get_sessionmaker()
    async with sessions() as session:
        row = await session.get(sl.SuperLinkPrepareAttempt, attempt_id)
        assert row is not None and row.outcome == "started" and row.finished_at is None
        budget = await session.get(sl.SuperLinkPrepareBudget, binding.run_id)
        assert budget is not None and budget.used_attempts == 1
    await prepare._finish_attempt(attempt_id, "timeout", "prepare_timeout")
    async with sessions() as session:
        row = await session.get(sl.SuperLinkPrepareAttempt, attempt_id)
        assert row is not None and row.outcome == "timeout"
        budget = await session.get(sl.SuperLinkPrepareBudget, binding.run_id)
        assert budget is not None and budget.used_attempts == 1


async def test_sl_0009_upgrades_existing_finalizations_in_place(pg):
    """A Run prepared before ``sl_0009`` keeps legacy behaviour after the upgrade.

    The nullable column is the whole compatibility contract: rows written by an
    older revision must survive with ``NULL`` and keep judging their own
    registration by what they advertised (nothing), never by today's setting.
    """
    async with store.get_engine().begin() as connection:
        await connection.run_sync(sl.Base.metadata.drop_all)
        await connection.execute(text("DROP TABLE IF EXISTS super_link_alembic_version"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC))
    await asyncio.to_thread(command.upgrade, cfg, "sl_0008_evidence_packages")

    sessions = store.get_sessionmaker()
    uid, pair = await seed_pair(sessions)
    legacy = await make_run(sessions, uid, pair, status="running")
    # Exactly the row shape an sl_0008 deployment has: no evidence_version column.
    async with sessions.begin() as session:
        await session.execute(
            text(
                "INSERT INTO super_link_finalizations "
                "(run_id, state, recovery_attempts, recovery_limit) "
                "VALUES (:run, 'executing', 0, 3)"
            ),
            {"run": legacy.run_id},
        )

    await asyncio.to_thread(command.upgrade, cfg, "head")

    engine = create_async_engine(get_config().database_url)
    try:
        async with engine.connect() as connection:
            columns = await connection.run_sync(
                lambda sync: {
                    column["name"]
                    for column in inspect(sync).get_columns("super_link_finalizations")
                }
            )
            frozen = await connection.scalar(
                text("SELECT evidence_version FROM super_link_finalizations WHERE run_id = :run"),
                {"run": legacy.run_id},
            )
    finally:
        await engine.dispose()
    assert "evidence_version" in columns
    assert frozen is None

    # The legacy Run keeps the capability it was dispatched with: v1/v2 delivery
    # still registers, so the upgrade did not silently disable the connection.
    registered = await runtime.register_from_worker(
        legacy.run_id,
        {
            "recipient_id": str(pair.single_id),
            "registration_key": str(uuid.uuid4()),
            "content": {
                "schema_version": 1,
                "body": "legacy delivery",
                "requests_execution": False,
            },
        },
    )
    assert registered["ok"] is True

    # v2 stays available too, so "legacy" is not just the v1 branch.
    registered_v2 = await runtime.register_from_worker(
        legacy.run_id,
        {
            "recipient_id": str(pair.single_id),
            "registration_key": str(uuid.uuid4()),
            "content": {
                "schema_version": 2,
                "body": "legacy v2 delivery",
                "requests_execution": False,
                "artifacts": [],
            },
        },
    )
    assert registered_v2["ok"] is True

    # ...and gains nothing: v3 is refused at the real entry point, repeatably,
    # because this Run never advertised it.
    v3 = {
        "recipient_id": str(pair.single_id),
        "registration_key": str(uuid.uuid4()),
        "content": {
            "schema_version": 3,
            "body": "旧 Run 不得登记 v3。",
            "declaration": "materials_support",
            "package": {
                "package_id": str(uuid.uuid4()),
                "package_version": 1,
                "package_digest": "a" * 64,
            },
        },
    }
    for _ in range(2):
        with pytest.raises(CollaborationError, match="evidence_contract_not_advertised"):
            await runtime.register_from_worker(legacy.run_id, v3)

    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkMessage)) == 2
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidence)) == 0


async def test_upgrade_head_is_idempotent_and_additive(pg, monkeypatch):
    # Base schema already exists (users/sessions/runs); drop only the optional
    # Super-link tables and let the real chain rebuild them.
    async with store.get_engine().begin() as connection:
        await connection.run_sync(sl.Base.metadata.drop_all)
        await connection.execute(text("DROP TABLE IF EXISTS super_link_alembic_version"))
    cfg = Config()
    cfg.set_main_option("script_location", str(ALEMBIC))
    await asyncio.to_thread(command.upgrade, cfg, "head")

    engine = create_async_engine(get_config().database_url)
    try:
        async with engine.connect() as connection:
            names = await connection.run_sync(lambda sync: set(inspect(sync).get_table_names()))
            columns = await connection.run_sync(
                lambda sync: {
                    column["name"] for column in inspect(sync).get_columns("super_link_evidence")
                }
            )
    finally:
        await engine.dispose()
    assert {
        "super_link_evidence_packages",
        "super_link_evidence_prepare_budget",
        "super_link_evidence_prepare_attempts",
        "super_link_correction_chains",
    } <= names
    assert {
        "source_message_id",
        "verification_status",
        "verification_scope_json",
        "locator_json",
    } <= columns
    # Running the same chain again is a no-op, not a duplicate-DDL failure.
    await asyncio.to_thread(command.upgrade, cfg, "head")


async def test_concurrent_prepares_cannot_exceed_the_package_limit(pg):
    _sessions, _uid, _pair, binding = await _case(pg)
    for _ in range(prepare.MAX_PACKAGES_PER_RUN - 1):
        await runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4()))

    # Both requests pass phase 1's unlocked count (3 < 4) and then contend for
    # the space row in phase 3, where the committed count is authoritative.
    results = await asyncio.gather(
        runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4())),
        runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4())),
        return_exceptions=True,
    )
    successes = [item for item in results if isinstance(item, dict)]
    failures = [item for item in results if isinstance(item, BaseException)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert str(failures[0]) == "package_limit_exceeded"
    async with store.get_sessionmaker()() as session:
        count = await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidencePackage))
    assert count == prepare.MAX_PACKAGES_PER_RUN


async def test_gc_never_deletes_an_in_flight_prepare(pg, monkeypatch):
    import threading

    _sessions, _uid, _pair, binding = await _case(pg)
    started = threading.Event()
    release = threading.Event()
    original = prepare._pack_and_stage

    def delayed(**kwargs):
        started.set()
        release.wait(5)
        return original(**kwargs)

    monkeypatch.setattr(prepare, "_pack_and_stage", delayed)
    task = asyncio.create_task(runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4())))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        # The write is in flight: no row exists yet and the directory is fresh.
        stats = await gc.cleanup_evidence_packages()
        assert stats["removed_packages"] == 0
    finally:
        release.set()
    result = await task
    assert result["ok"] is True
    package_dir = (
        Path(get_config().runs_root)
        / binding.run_id.hex
        / "ws"
        / "outputs"
        / "scratch"
        / "superlink-evidence"
        / result["package_id"]
    )
    assert (package_dir / "manifest.json").exists()


def _package_dir(binding, package_id):
    return (
        Path(get_config().runs_root)
        / binding.run_id.hex
        / "ws"
        / "outputs"
        / "scratch"
        / "superlink-evidence"
        / package_id
    )


async def _register_prepared(sessions, binding, pair, prepared):
    async with sessions.begin() as session:
        message = await service.register(
            session,
            binding=binding,
            recipient_id=pair.single_id,
            registration_key=uuid.uuid4(),
            content=PackageDelivery(
                body="claim",
                declaration="materials_support",
                package=EvidencePackageRef(
                    package_id=uuid.UUID(prepared["package_id"]),
                    package_version=1,
                    package_digest=prepared["package_digest"],
                ),
            ),
        )
        await events.seal_changes(session)
    return message


_BACKDATE = timedelta(hours=25)


async def _backdate_package(sessions, prepared, age=_BACKDATE):
    old = datetime.now(UTC) - age
    async with sessions.begin() as session:
        row = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        row.created_at = old


async def test_gc_first_then_registration_is_refused(pg):
    sessions, _uid, pair, binding = await _case(pg)
    prepared = await runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4()))
    await _backdate_package(sessions, prepared)

    stats = await gc.cleanup_evidence_packages()
    assert stats["discarded_packages"] == 1
    assert not _package_dir(binding, prepared["package_id"]).exists()

    with pytest.raises(CollaborationError, match="package_not_current"):
        await _register_prepared(sessions, binding, pair, prepared)
    async with sessions() as session:
        row = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        assert row is not None and row.state == "discarded" and row.message_id is None


async def test_registration_holds_the_row_lock_against_gc(pg, monkeypatch):
    import threading

    sessions, _uid, pair, binding = await _case(pg)
    prepared = await runtime.prepare_from_worker(binding.run_id, _payload(uuid.uuid4()))
    await _backdate_package(sessions, prepared)
    started = threading.Event()
    release = threading.Event()
    original = runtime._read_package_item

    def slow(*args, **kwargs):
        started.set()
        release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(runtime, "_read_package_item", slow)
    registration = asyncio.create_task(_register_prepared(sessions, binding, pair, prepared))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        # Registration holds the package row; GC must block and then re-check.
        cleanup = asyncio.create_task(gc.cleanup_evidence_packages())
        await asyncio.sleep(0.3)
    finally:
        release.set()
    message = await registration
    stats = await cleanup

    assert stats["discarded_packages"] == 0
    package_dir = _package_dir(binding, prepared["package_id"])
    assert (package_dir / "manifest.json").exists()
    async with sessions() as session:
        row = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        assert row is not None and row.state == "registered"
        assert row.message_id == message.id
        evidence = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkEvidence)
            .where(sl.SuperLinkEvidence.message_id == message.id)
        )
        assert evidence == 1
