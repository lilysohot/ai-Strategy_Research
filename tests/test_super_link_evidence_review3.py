"""Regressions for the third persistence review (2026-11-24, 4 findings)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
from sqlalchemy import select

from server.super_link import models as sl
from server.super_link import prepare, safe_fs, service
from server.super_link.contracts import (
    CollaborationError,
    EvidencePackageRef,
    PackageDelivery,
)
from tests.test_super_link_evidence_prepare import _budget, _env, _prepare, _selection


async def _prepare_one(monkeypatch):
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    package_dir = (
        run_dir / "ws" / "outputs" / "scratch" / "superlink-evidence" / prepared["package_id"]
    )
    return sessions, pair, binding, run_dir, prepared, package_dir


async def _register(sessions, binding, pair, prepared):
    async with sessions.begin() as session:
        return await service.register(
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


async def test_registration_refuses_a_symlinked_version_directory(monkeypatch, tmp_path):
    sessions, pair, binding, _run_dir, prepared, package_dir = await _prepare_one(monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    item = prepared["items"][0]
    (outside / "stolen.txt").write_bytes(b"revenue grew 12%")
    # Keep the real v1 files out of reach, then point v1 at bytes we control.
    manifest_path = package_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["items"][0]["file"] = "stolen.txt"
    os.chmod(package_dir, 0o755)
    manifest_path.chmod(0o644)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (package_dir / "v1").rename(package_dir / "v1-real")
    (package_dir / "v1").symlink_to(outside, target_is_directory=True)

    with pytest.raises(CollaborationError, match="package_corrupt"):
        await asyncio.wait_for(_register(sessions, binding, pair, prepared), 5)
    assert item["item_key"]


async def test_registration_does_not_block_on_a_named_pipe(monkeypatch):
    sessions, pair, binding, _run_dir, prepared, package_dir = await _prepare_one(monkeypatch)
    version = package_dir / "v1"
    manifest = json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))
    file_name = manifest["items"][0]["file"]
    os.chmod(package_dir, 0o755)
    version.rename(package_dir / "v1-real")
    version.mkdir()
    os.mkfifo(version / file_name)
    os.chmod(package_dir, 0o755)
    os.chmod(version, 0o755)

    with pytest.raises(CollaborationError, match="package_corrupt"):
        # If O_NONBLOCK were missing this would hang instead of failing.
        await asyncio.wait_for(_register(sessions, binding, pair, prepared), 5)


async def test_staging_never_uses_name_based_chmod(monkeypatch):
    monkeypatch.setattr(os, "chmod", _forbidden)
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    item = prepared["items"][0]
    staged = run_dir / "ws" / "outputs" / "scratch" / "superlink-evidence"
    files = list(staged.glob("*/v1/*"))
    assert len(files) == 1
    assert files[0].stat().st_mode & 0o777 == 0o444
    assert (staged / prepared["package_id"] / "v1").stat().st_mode & 0o777 == 0o555
    assert item["item_key"]


def _forbidden(*args, **kwargs):
    raise AssertionError("name-based chmod can hit a swapped-in symlink")


async def test_entry_shape_errors_are_charged(monkeypatch):
    sessions, _uid, _pair, binding, _run_dir = await _env(monkeypatch)
    for _ in range(prepare.MAX_PREPARE_ATTEMPTS_PER_RUN):
        with pytest.raises(CollaborationError, match="invalid_selection"):
            await prepare.prepare_from_worker(
                binding.run_id,
                {
                    "package_key": str(uuid.uuid4()),
                    "declaration": "materials_support",
                    "selections": {},
                },
            )
    assert await _budget(sessions, binding.run_id) == prepare.MAX_PREPARE_ATTEMPTS_PER_RUN
    with pytest.raises(CollaborationError, match="prepare_budget_exhausted"):
        await prepare.prepare_from_worker(
            binding.run_id,
            {
                "package_key": str(uuid.uuid4()),
                "declaration": "materials_support",
                "selections": {},
            },
        )
    async with sessions() as session:
        rows = list(
            await session.scalars(
                select(sl.SuperLinkPrepareAttempt).where(
                    sl.SuperLinkPrepareAttempt.source_run_id == binding.run_id
                )
            )
        )
    assert len(rows) == prepare.MAX_PREPARE_ATTEMPTS_PER_RUN
    assert {row.outcome for row in rows} == {"rejected"}


def test_read_child_rejects_a_fifo_without_blocking(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    parent = safe_fs.open_root(tmp_path)
    try:
        with pytest.raises(OSError):
            safe_fs.read_child(parent, "pipe", 1024)
    finally:
        os.close(parent)
