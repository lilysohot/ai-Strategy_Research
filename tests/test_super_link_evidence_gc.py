"""GC lane: only unreferenced or discarded packages are removed (design §6.4)."""

from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from server.config import get_config
from server.super_link import events, gc, prepare, service
from server.super_link import models as sl
from server.super_link.contracts import EvidencePackageRef, PackageDelivery
from tests.test_super_link_evidence_prepare import _env, _prepare, _selection


@pytest.fixture(autouse=True)
def _reset_gc_state():
    gc._scan_cursor = None
    gc._scan_root = None
    yield
    gc._scan_cursor = None
    gc._scan_root = None


def _age(path, moment: datetime) -> None:
    stamp = moment.timestamp()
    os.utime(path, (stamp, stamp))


def _evidence_root(run_dir):
    return run_dir / "ws" / "outputs" / "scratch" / "superlink-evidence"


async def _row(sessions, package_id):
    async with sessions() as session:
        return await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(str(package_id)))


async def _register(sessions, binding, pair, prepared):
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


async def test_gc_keeps_live_prepares_and_fresh_directories(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    root = _evidence_root(run_dir)
    package_dir = root / prepared["package_id"]
    os.chmod(package_dir, 0o755)
    (package_dir / ".staging-fresh").mkdir()

    # A directory with no row is untouched inside its 24h window.
    orphan = root / str(uuid.uuid4())
    orphan.mkdir()

    stats = await gc.cleanup_evidence_packages()
    assert stats["removed_packages"] == 0
    assert stats["removed_staging"] == 0
    assert package_dir.exists() and (package_dir / "v1").exists()
    assert orphan.exists()
    row = await _row(sessions, prepared["package_id"])
    assert row is not None and row.state == "fixed"


async def test_gc_keeps_registered_packages_even_when_old(monkeypatch):
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    await _register(sessions, binding, pair, prepared)
    root = _evidence_root(run_dir)
    package_dir = root / prepared["package_id"]
    old = datetime.now(UTC) - timedelta(hours=48)
    async with sessions.begin() as session:
        row = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        row.created_at = old
    _age(package_dir, old)

    stats = await gc.cleanup_evidence_packages()
    assert stats["removed_packages"] == 0
    assert stats["discarded_packages"] == 0
    assert (package_dir / "v1" / "manifest.json").exists() or (
        package_dir / "manifest.json"
    ).exists()
    row = await _row(sessions, prepared["package_id"])
    assert row is not None and row.state == "registered"


async def test_gc_removes_orphan_version_directories_after_24h(monkeypatch):
    _sessions, _uid, _pair, _binding, run_dir = await _env(monkeypatch)
    root = _evidence_root(run_dir)
    root.mkdir(parents=True, exist_ok=True)
    orphan = root / str(uuid.uuid4())
    (orphan / "v1").mkdir(parents=True)
    (orphan / "v1" / "x.txt").write_text("x", encoding="utf-8")
    _age(orphan, datetime.now(UTC) - timedelta(hours=25))

    stats = await gc.cleanup_evidence_packages()
    assert stats["removed_packages"] == 1
    assert not orphan.exists()


async def test_gc_removes_stale_staging_but_keeps_the_package(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    root = _evidence_root(run_dir)
    package_dir = root / prepared["package_id"]
    os.chmod(package_dir, 0o755)
    stale = package_dir / ".staging-crashed"
    stale.mkdir()
    (stale / "half.txt").write_text("partial", encoding="utf-8")
    _age(stale, datetime.now(UTC) - timedelta(hours=2))

    stats = await gc.cleanup_evidence_packages()
    assert stats["removed_staging"] == 1
    assert not stale.exists()
    assert (package_dir / "v1").exists()


async def test_gc_discards_old_unregistered_fixed_package(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    root = _evidence_root(run_dir)
    package_dir = root / prepared["package_id"]
    old = datetime.now(UTC) - timedelta(hours=25)
    async with sessions.begin() as session:
        row = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        row.created_at = old
    _age(package_dir, old)

    stats = await gc.cleanup_evidence_packages()
    assert stats["discarded_packages"] == 1
    assert stats["removed_packages"] == 1
    assert not package_dir.exists()
    row = await _row(sessions, prepared["package_id"])
    assert row is not None and row.state == "discarded"
    # The attempt row and its credit are untouched by GC.
    async with sessions() as session:
        used = await session.get(sl.SuperLinkPrepareBudget, binding.run_id)
        assert used is not None and used.used_attempts == 1


async def test_gc_audits_crashed_started_attempts_without_refunding(monkeypatch):
    sessions, _uid, _pair, binding, _run_dir = await _env(monkeypatch)
    attempt_id, _used = await prepare._reserve_attempt(
        binding.run_id,
        package_key=uuid.uuid4(),
        digest="c" * 64,
        declaration="materials_support",
    )
    async with sessions.begin() as session:
        row = await session.get(sl.SuperLinkPrepareAttempt, attempt_id)
        row.started_at = datetime.now(UTC) - timedelta(hours=2)

    stats = await gc.cleanup_evidence_packages()
    assert stats["audited_attempts"] == 1
    async with sessions() as session:
        row = await session.get(sl.SuperLinkPrepareAttempt, attempt_id)
        assert row is not None
        assert (row.outcome, row.error_code) == ("timeout", "prepare_timeout")
        assert row.finished_at is not None
        budget = await session.get(sl.SuperLinkPrepareBudget, binding.run_id)
        assert budget is not None and budget.used_attempts == 1


async def test_gc_skips_a_symlinked_evidence_root(monkeypatch, tmp_path):
    _sessions, _uid, _pair, _binding, run_dir = await _env(monkeypatch)
    outside = tmp_path / "outside"
    victim = outside / str(uuid.uuid4())
    (victim / "v1").mkdir(parents=True)
    _age(victim, datetime.now(UTC) - timedelta(hours=48))
    scratch = run_dir / "ws" / "outputs" / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "superlink-evidence").symlink_to(outside, target_is_directory=True)

    stats = await gc.cleanup_evidence_packages()
    assert stats["removed_packages"] == 0
    assert victim.exists() and (victim / "v1").exists()


async def test_gc_unlinks_a_symlinked_package_entry_only(monkeypatch, tmp_path):
    _sessions, _uid, _pair, _binding, run_dir = await _env(monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    root = _evidence_root(run_dir)
    root.mkdir(parents=True, exist_ok=True)
    link = root / str(uuid.uuid4())
    link.symlink_to(outside, target_is_directory=True)

    stats = await gc.cleanup_evidence_packages()
    assert stats["removed_packages"] == 1
    assert not link.exists()
    assert (outside / "keep.txt").exists()


async def test_cleanup_lane_is_throttled(monkeypatch):
    _sessions, _uid, _pair, _binding, _run_dir = await _env(monkeypatch)
    gc._last_run = 0.0
    assert await gc.run_cleanup_lane() is not None
    gc._last_run = time.monotonic()
    assert await gc.run_cleanup_lane() is None


async def test_scan_window_advances_past_the_first_page(monkeypatch):
    _sessions, _uid, _pair, _binding, _run_dir = await _env(monkeypatch)
    runs_root = get_config().runs_root
    old = datetime.now(UTC) - timedelta(hours=48)
    created = 501
    for _ in range(created):
        package = (
            runs_root
            / uuid.uuid4().hex
            / "ws"
            / "outputs"
            / "scratch"
            / "superlink-evidence"
            / str(uuid.uuid4())
        )
        package.mkdir(parents=True)
        _age(package, old)

    first = await gc.cleanup_evidence_packages()
    second = await gc.cleanup_evidence_packages()
    assert first["removed_packages"] + second["removed_packages"] == created
    leftover = list(runs_root.glob("*/ws/outputs/scratch/superlink-evidence/*"))
    assert leftover == []
