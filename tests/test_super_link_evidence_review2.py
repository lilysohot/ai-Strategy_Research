"""Regressions for the second persistence review (2026-11-24, 7 findings)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import uuid

import pytest
from sqlalchemy import func, select

from server.super_link import events, prepare, service
from server.super_link import models as sl
from server.super_link.contracts import (
    CollaborationError,
    EvidencePackageRef,
    PackageDelivery,
)
from tests.test_super_link_evidence_prepare import (
    _budget,
    _env,
    _prepare,
    _selection,
)


async def _package_row(sessions, package_id):
    async with sessions() as session:
        return await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(str(package_id)))


async def test_replay_after_goal_bump_is_not_current(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    key = uuid.uuid4()
    first = await _prepare(binding, key, [_selection("report.md")])

    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, binding.space_id)
        space.goal_version += 1

    with pytest.raises(CollaborationError, match="package_not_current"):
        await _prepare(binding, key, [_selection("report.md")])
    # The old package still exists, untouched, under its original goal version.
    row = await _package_row(sessions, first["package_id"])
    assert row is not None and row.goal_version == 1


async def test_registration_refuses_a_package_from_an_older_goal(monkeypatch):
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    first = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, binding.space_id)
        space.goal_version += 1

    async with sessions.begin() as session:
        with pytest.raises(CollaborationError, match="package_not_current"):
            await service.register(
                session,
                binding=binding,
                recipient_id=pair.single_id,
                registration_key=uuid.uuid4(),
                content=PackageDelivery(
                    body="stale package",
                    declaration="materials_support",
                    package=EvidencePackageRef(
                        package_id=uuid.UUID(first["package_id"]),
                        package_version=1,
                        package_digest=first["package_digest"],
                    ),
                ),
            )
        await session.rollback()
    row = await _package_row(sessions, first["package_id"])
    assert row is not None and row.state == "fixed"


async def test_output_reader_refuses_a_symlinked_parent(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    outputs = run_dir / "ws" / "outputs"
    (outputs / "scratch").mkdir(exist_ok=True)
    (outputs / "scratch" / "secret.txt").write_text("internal", encoding="utf-8")
    (outputs / "alias").symlink_to(outputs / "scratch", target_is_directory=True)

    with pytest.raises(CollaborationError, match="source_not_accessible"):
        await _prepare(binding, uuid.uuid4(), [_selection("alias/secret.txt")])


async def test_handoff_reader_refuses_a_replaced_handoffs_root(monkeypatch, tmp_path):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    outside = tmp_path / "outside"
    (outside / "analyst" / "nvda").mkdir(parents=True)
    body = b"data centre revenue grew 12%"
    (outside / "analyst" / "nvda" / "abc.md").write_bytes(body)
    (outside / "analyst" / "nvda" / "abc.md.handoff.json").write_text(
        json.dumps(
            {
                "ref": "/outputs/scratch/handoffs/analyst/nvda/abc.md",
                "sha256": hashlib.sha256(body).hexdigest(),
                "producer": "analyst",
            }
        ),
        encoding="utf-8",
    )
    scratch = run_dir / "ws" / "outputs" / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "handoffs").symlink_to(outside, target_is_directory=True)
    selection = {
        "source_kind": "handoff",
        "ref": "/outputs/scratch/handoffs/analyst/nvda/abc.md",
        "mode": "quote",
        "quote": "revenue grew 12%",
        "material_type": "research_synthesis",
        "supports": "收入同比",
    }
    with pytest.raises(CollaborationError, match="source_not_accessible"):
        await _prepare(binding, uuid.uuid4(), [selection])


async def test_oversized_handoff_manifest_is_bounded(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    handoffs = run_dir / "ws" / "outputs" / "scratch" / "handoffs" / "analyst" / "nvda"
    handoffs.mkdir(parents=True)
    body = b"revenue grew 12%"
    target = handoffs / "abc.md"
    target.write_bytes(body)
    (handoffs / "abc.md.handoff.json").write_bytes(b"{" + b" " * (4 * 1024 * 1024 + 1))
    selection = {
        "source_kind": "handoff",
        "ref": "/outputs/scratch/handoffs/analyst/nvda/abc.md",
        "mode": "quote",
        "quote": "revenue grew 12%",
        "material_type": "research_synthesis",
        "supports": "x",
    }
    with pytest.raises(CollaborationError, match="source_too_large"):
        await _prepare(binding, uuid.uuid4(), [selection])


async def test_invalid_selection_is_charged(monkeypatch):
    sessions, _uid, _pair, binding, _run_dir = await _env(monkeypatch)
    # Structurally invalid (mode=quote without a quote): rejected by
    # ``canonical_request`` rather than by any source read.
    bad = {
        "source_kind": "output",
        "ref": "report.md",
        "mode": "quote",
        "material_type": "original",
        "supports": "x",
    }
    for _ in range(prepare.MAX_PREPARE_ATTEMPTS_PER_RUN):
        with pytest.raises(CollaborationError, match="invalid_selection"):
            await _prepare(binding, uuid.uuid4(), [bad])
    assert await _budget(sessions, binding.run_id) == prepare.MAX_PREPARE_ATTEMPTS_PER_RUN
    with pytest.raises(CollaborationError, match="prepare_budget_exhausted"):
        await _prepare(binding, uuid.uuid4(), [bad])
    async with sessions() as session:
        outcomes = {
            row.outcome
            for row in await session.scalars(
                select(sl.SuperLinkPrepareAttempt).where(
                    sl.SuperLinkPrepareAttempt.source_run_id == binding.run_id
                )
            )
        }
    assert outcomes == {"rejected"}


async def test_discarded_package_reports_state_before_digest(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    key = uuid.uuid4()
    await _prepare(binding, key, [_selection("report.md")])
    async with sessions.begin() as session:
        row = await session.scalar(
            select(sl.SuperLinkEvidencePackage).where(
                sl.SuperLinkEvidencePackage.package_key == key
            )
        )
        row.state = "discarded"

    with pytest.raises(CollaborationError, match="package_not_current"):
        await _prepare(binding, key, [_selection("report.md", quote="revenue")])
    # A state error is not an attempt: nothing was charged for it.
    assert await _budget(sessions, binding.run_id) == 1


async def test_external_cancel_stops_work_and_cleans_up(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    original = prepare._pack_and_stage

    def delayed(**kwargs):
        started.set()
        release.wait(5)
        try:
            return original(**kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(prepare, "_pack_and_stage", delayed)
    task = asyncio.create_task(_prepare(binding, uuid.uuid4(), [_selection("report.md")]))
    assert await asyncio.to_thread(started.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    # Wait for the abandoned thread itself, not a wall-clock guess: it must not
    # leave a package behind after the attempt has already been closed.
    assert await asyncio.to_thread(finished.wait, 2)
    await asyncio.sleep(0.05)

    root = run_dir / "ws" / "outputs" / "scratch" / "superlink-evidence"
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
        assert (attempt.outcome, attempt.error_code) == ("rejected", "prepare_cancelled")
        assert attempt.finished_at is not None
        # Cancellation cleanup never commits the package it was interrupted on.
        assert (
            await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidencePackage)) == 0
        )
    # The reservation committed before the cancel: the charge stays, once.
    assert await _budget(sessions, binding.run_id) == 1


async def test_no_material_facts_may_carry_a_real_package(monkeypatch):
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    async with sessions.begin() as session:
        message = await service.register(
            session,
            binding=binding,
            recipient_id=pair.single_id,
            registration_key=uuid.uuid4(),
            content=PackageDelivery(
                body="context only; no claim is asserted",
                declaration="no_material_facts",
                package=EvidencePackageRef(
                    package_id=uuid.UUID(prepared["package_id"]),
                    package_version=1,
                    package_digest=prepared["package_digest"],
                ),
            ),
        )
        await events.seal_changes(session)
    assert message.evidence_declaration == "no_material_facts"
    async with sessions() as session:
        rows = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkEvidence)
            .where(sl.SuperLinkEvidence.message_id == message.id)
        )
    assert rows == 1
