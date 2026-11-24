"""Boundary regressions for the host handoff contract (review round 2).

Each test reproduces a probe that failed before the fix: authorization,
frozen goal/review identity, pre-launch cancellation, programmatic recovery
gating and hash-verified evidence staging.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from frontier_agent.core.tool import ToolOutcome
from plugins.tools.publish_handoff import publish_handoff
from plugins.tools.submit_report import submit_report
from server import artifacts, dispatch_outbox, store
from server.config import run_dir_for
from server.super_link import handoff, management, runtime
from server.super_link import models as sl
from server.super_link.contracts import CollaborationError
from tests.test_agent_team_file_handoff import handoff_runtime as _handoff_runtime
from tests.test_handoff_controller import controller, scope_for
from tests.test_super_link_handoff_host import case as _case
from tests.test_super_link_handoff_host import correction, finish, revision_args
from tests.test_team_atomic_delivery import turn_context
from workflows._shared.handoff import (
    HANDOFF_KEY,
    RECOVERY_ALLOWED_TOOLS,
    HandoffObserver,
    metadata_is_recovery,
    recovery_allows,
)

case = _case
handoff_runtime = _handoff_runtime


async def _changes(sessions, run_id) -> int:
    async with sessions() as session:
        return await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkEvent)
            .where(
                sl.SuperLinkEvent.type == "sl.handoff.changed",
                sl.SuperLinkEvent.run_id == run_id,
            )
        )


async def test_revoked_owner_cannot_write_a_decision(case):
    sessions, uid, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    before = await _changes(sessions, run_id)
    async with sessions.begin() as session:
        (await session.get(store.User, uid)).status = "disabled"
    with pytest.raises(CollaborationError, match="handoff_not_authorized"):
        await handoff.resolve_from_worker(
            run_id,
            {
                "kind": "ended",
                "decision_key": str(uuid.uuid4()),
                "expected_version": 1,
                "reason": "closed by a revoked owner",
            },
        )
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "pending" and row.outcome_version == 1
    # A refused write produces no event either.
    assert await _changes(sessions, run_id) == before


async def test_deleted_session_cannot_write_a_decision(case):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    before = await _changes(sessions, run_id)
    async with sessions.begin() as session:
        run = await session.get(store.Run, run_id)
        research = await session.get(store.Session, run.session_id)
        research.deleted_at = datetime.now(UTC)
    with pytest.raises(CollaborationError, match="handoff_not_authorized"):
        await handoff.resolve_from_worker(
            run_id,
            {
                "kind": "ended",
                "decision_key": str(uuid.uuid4()),
                "expected_version": 1,
                "reason": "after the session was soft-deleted",
            },
        )
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "pending" and row.outcome_version == 1
    assert await _changes(sessions, run_id) == before


async def test_revoked_owner_cannot_read_the_contract(case):
    sessions, uid, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    async with sessions.begin() as session:
        (await session.get(store.User, uid)).status = "disabled"
    with pytest.raises(CollaborationError, match="handoff_not_authorized"):
        await handoff.contract_from_worker(run_id, {})
    with pytest.raises(CollaborationError, match="handoff_not_authorized"):
        await handoff.status_from_worker(run_id, {})


async def test_deleted_session_cannot_read_the_contract(case):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    async with sessions.begin() as session:
        run = await session.get(store.Run, run_id)
        (await session.get(store.Session, run.session_id)).deleted_at = datetime.now(UTC)
    with pytest.raises(CollaborationError, match="handoff_not_authorized"):
        await handoff.status_from_worker(run_id, {})


async def test_queued_run_stopped_before_launch_is_settled(case):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    assert await dispatch_outbox.stop_queued_run(run_id=run_id)
    assert await handoff.settle_pending() == 1
    async with sessions() as session:
        # No finalization row exists: the sweep must not require one.
        assert await session.get(sl.SuperLinkFinalization, run_id) is None
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "missing"
        assert row.error_code == "handoff_run_not_complete"


async def test_goal_change_cannot_satisfy_the_frozen_contract(case):
    sessions, _, pair = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, pair.space_id)
        space.goal_version += 1
    try:
        result = await runtime.register_from_worker(run_id, revision_args(pair, mid))
    except CollaborationError:
        return
    assert result["handoff"]["outcome"] == "pending"
    async with sessions() as session:
        row = await session.get(sl.SuperLinkHandoff, run_id)
        assert row.outcome == "pending" and row.message_id is None


async def test_newer_review_blocks_the_old_recovery(case):
    sessions, uid, pair = case
    mid, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    async with sessions.begin() as session:
        review = await session.get(sl.SuperLinkReview, mid)
        review.attempt_count += 1
        review.verdict = "pass"
    with pytest.raises(CollaborationError, match="stale_handoff_obligation"):
        await management.recover(
            uid,
            pair.space_id,
            management.RecoveryRequest(
                action="handoff_retry",
                target_id=run_id,
                idempotency_key=uuid.uuid4(),
                reason="revive a correction that passed afterwards",
                expected_handoff_version=2,
            ),
        )
    async with sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkHandoff)
            .where(sl.SuperLinkHandoff.recovery_index > 0)
        )
        assert count == 0


async def test_recovery_blocks_business_side_effects_at_every_turn():
    origin = str(uuid.uuid4())
    c, _ = controller(
        task_kind="recovery", recovery_index=1, parent_run_id=origin, root_run_id=origin
    )
    with scope_for(c):
        observer = HandoffObserver(c)
        first = turn_context(turn=1, max_turns=100)
        await observer.on_before_llm(first)
        blocked = await observer.on_tool_call(first, {"name": "submit_watch_intents", "args": {}})
        assert blocked is not None and blocked.skip_is_error
        later = turn_context(turn=6, max_turns=100)
        await observer.on_before_llm(later)
        again = await observer.on_tool_call(later, {"name": "submit_watch_intents", "args": {}})
        assert again is not None and again.skip_is_error
        # The handoff itself stays available.
        assert await observer.on_tool_call(first, {"name": "register_super_link_delivery"}) is None
    assert recovery_allows("register_super_link_delivery")
    assert recovery_allows("resolve_super_link_handoff")
    # Task-internal file handoff stays available: it is the only legal source
    # of ``submit_report.attachments`` references.
    assert recovery_allows("publish_handoff")
    assert not recovery_allows("submit_watch_intents")
    assert not recovery_allows("bash")
    assert not recovery_allows("run_python_code")
    assert "submit_watch_intents" not in RECOVERY_ALLOWED_TOOLS


async def test_recovery_member_publishes_a_file_and_submits_it_as_attachment(handoff_runtime):
    """The scoped publish -> attachment chain must survive the recovery gate."""
    workspace, _outputs = handoff_runtime
    (workspace / "recovered.csv").write_text("ticker,value\nAAA,42\n", encoding="utf-8")
    raw = await publish_handoff.func(
        source_path="/workspace/recovered.csv", label="recovered-evidence"
    )
    assert not isinstance(raw, ToolOutcome)
    published = json.loads(raw)
    assert published["ref"].startswith("/outputs/scratch/handoffs/")
    accepted = await submit_report.func(
        "Scope: recovered evidence\nFindings: see attachment",
        attachments=[published["ref"]],
    )
    assert isinstance(accepted, str)
    # The same two tools are not intercepted by the recovery gate.
    origin = str(uuid.uuid4())
    c, _ = controller(
        task_kind="recovery", recovery_index=1, parent_run_id=origin, root_run_id=origin
    )
    with scope_for(c):
        observer = HandoffObserver(c)
        ctx = turn_context(turn=2, max_turns=100)
        await observer.on_before_llm(ctx)
        for name in ("publish_handoff", "submit_report"):
            assert await observer.on_tool_call(ctx, {"name": name}) is None


async def test_recovery_tool_filter_reads_run_metadata():
    origin = str(uuid.uuid4())
    c, _ = controller(
        task_kind="recovery", recovery_index=1, parent_run_id=origin, root_run_id=origin
    )
    assert metadata_is_recovery({HANDOFF_KEY: c})
    assert not metadata_is_recovery({})
    plain, _ = controller()
    assert not metadata_is_recovery({HANDOFF_KEY: plain})


async def test_recovery_rejects_a_mutated_artifact(case):
    sessions, _, _ = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    folder = artifacts.outputs_dir_for(run_id.hex)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.md").write_text("mutated bytes")
    async with sessions.begin() as session:
        session.add(
            store.Artifact(
                run_id=run_id,
                rel_path="report.md",
                sha256=hashlib.sha256(b"original bytes").hexdigest(),
            )
        )
    async with sessions() as session:
        run = await session.get(store.Run, run_id)
        with pytest.raises(CollaborationError, match="recovery_evidence_mutated"):
            await management._recovery_evidence(session, run)


async def test_recovery_stages_verified_copies_for_the_new_run(case):
    sessions, uid, pair = case
    _, _, run_id = await correction(case)
    await runtime.prepare(run_id, None)
    await finish(sessions, run_id)
    assert await runtime.finalize(run_id) is True
    payload = b"archived report bytes"
    digest = hashlib.sha256(payload).hexdigest()
    folder = artifacts.outputs_dir_for(run_id.hex)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.md").write_bytes(payload)
    async with sessions.begin() as session:
        session.add(store.Artifact(run_id=run_id, rel_path="report.md", sha256=digest))
    result = await management.recover(
        uid,
        pair.space_id,
        management.RecoveryRequest(
            action="handoff_retry",
            target_id=run_id,
            idempotency_key=uuid.uuid4(),
            reason="register the revision from verified archived bytes",
            expected_handoff_version=2,
        ),
    )
    assert result["outcome"] == "recovery_scheduled"
    new_run = uuid.UUID(result["run_id"])
    staged = run_dir_for(new_run.hex) / "inputs" / "recovery" / f"{digest[:16]}-report.md"
    assert staged.is_file() and staged.read_bytes() == payload
    # The staged copy is read-only input, never a new output claim.
    assert not (artifacts.outputs_dir_for(new_run.hex) / "report.md").exists()


async def _recovered_run(case):
    """Publish, block, finalize, then schedule the one bounded recovery Run."""
    sessions, uid, pair = case
    mid, _, origin_run = await correction(case)
    await runtime.prepare(origin_run, None)
    await finish(sessions, origin_run)
    assert await runtime.finalize(origin_run) is True
    payload = b"archived report bytes"
    digest = hashlib.sha256(payload).hexdigest()
    folder = artifacts.outputs_dir_for(origin_run.hex)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.md").write_bytes(payload)
    async with sessions.begin() as session:
        session.add(store.Artifact(run_id=origin_run, rel_path="report.md", sha256=digest))
    request = management.RecoveryRequest(
        action="handoff_retry",
        target_id=origin_run,
        idempotency_key=uuid.uuid4(),
        reason="register the revision from verified archived bytes",
        expected_handoff_version=2,
    )
    result = await management.recover(uid, pair.space_id, request)
    assert result["outcome"] == "recovery_scheduled"
    return (
        sessions,
        uid,
        pair,
        mid,
        origin_run,
        uuid.UUID(result["run_id"]),
        payload,
        request,
        result,
    )


async def _dispatch_count(sessions, run_id) -> int:
    async with sessions() as session:
        return await session.scalar(
            select(func.count())
            .select_from(store.RunDispatch)
            .where(store.RunDispatch.run_id == run_id)
        )


async def test_handoff_recovery_replays_once_and_leaves_the_origin_untouched(case):
    (
        sessions,
        uid,
        pair,
        _mid,
        origin_run,
        recovery_run,
        payload,
        request,
        result,
    ) = await _recovered_run(case)

    async def snapshot():
        async with sessions() as session:
            return (
                await session.scalar(select(func.count()).select_from(sl.SuperLinkMessage)),
                await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidence)),
                await session.scalar(select(func.count()).select_from(store.Artifact)),
                (await session.get(store.Run, origin_run)).status,
            )

    scheduled = await snapshot()
    # Same idempotency key: the recorded outcome comes back, no second Run.
    assert await management.recover(uid, pair.space_id, request) == result
    # A fresh key for the same obligation is refused by the host, not repeated.
    with pytest.raises(CollaborationError, match="handoff_recovery_exists"):
        await management.recover(
            uid, pair.space_id, request.model_copy(update={"idempotency_key": uuid.uuid4()})
        )
    # Neither replay added a message, an evidence row or an artifact.
    assert await snapshot() == scheduled
    # One outbox row for the recovery Run: a replay never dispatches twice.
    assert await _dispatch_count(sessions, recovery_run) == 1
    # Reuse copies: the origin keeps its bytes and its terminal state.
    assert scheduled[3] == "completed"
    assert (artifacts.outputs_dir_for(origin_run.hex) / "report.md").read_bytes() == payload


async def test_recovery_run_registration_replays_without_a_second_message(case):
    (
        sessions,
        _uid,
        _pair,
        mid,
        origin_run,
        recovery_run,
        _payload,
        _request,
        _result,
    ) = await _recovered_run(case)
    await runtime.prepare(recovery_run, None)
    contract = (await handoff.contract_from_worker(recovery_run, {}))["contract"]
    assert contract["task_kind"] == "recovery"
    assert contract["parent_run_id"] == str(origin_run)

    args = {
        "recipient_id": contract["recipient_id"],
        "registration_key": str(uuid.uuid4()),
        "content": {"body": "recovered delivery", "requests_execution": False},
        "revises_message_id": str(mid),
    }
    first = await runtime.register_from_worker(recovery_run, args)
    # A retry after a lost response reuses the same identity.
    second = await runtime.register_from_worker(recovery_run, args)
    assert second["message_id"] == first["message_id"]
    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkMessage)
                .where(sl.SuperLinkMessage.source_run_id == recovery_run)
            )
            == 1
        )
        # Registering reuses archived results; it never starts a business action.
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkExecution)) == 0
    assert await _dispatch_count(sessions, recovery_run) == 1


@pytest.mark.parametrize(
    ("contract", "content", "error"),
    [
        (
            0,
            {"schema_version": 3, "body": "x", "declaration": "no_material_facts"},
            "contract_not_advertised",
        ),
        (
            3,
            {"schema_version": 1, "body": "x", "requests_execution": False},
            "contract_required",
        ),
    ],
)
async def test_recovery_run_judges_registration_by_its_own_frozen_contract(
    case, monkeypatch, contract, content, error
):
    """A recovery Run is an ordinary Run for capability purposes: no drift, no upgrade."""
    from server.config import get_config

    (
        sessions,
        _uid,
        _pair,
        mid,
        _origin,
        recovery_run,
        _payload,
        _request,
        _result,
    ) = await _recovered_run(case)
    monkeypatch.setattr(get_config(), "super_link_evidence_contract", contract)
    await runtime.prepare(recovery_run, None)
    recipient = (await handoff.contract_from_worker(recovery_run, {}))["contract"]["recipient_id"]

    with pytest.raises(CollaborationError, match=f"evidence_{error}"):
        await runtime.register_from_worker(
            recovery_run,
            {
                "recipient_id": recipient,
                "registration_key": str(uuid.uuid4()),
                "content": content,
                "revises_message_id": str(mid),
            },
        )
    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkMessage)
                .where(sl.SuperLinkMessage.source_run_id == recovery_run)
            )
            == 0
        )


async def test_recovery_run_prepares_and_registers_v3_evidence(case, monkeypatch):
    """Recovery input -> preparation -> v3 registration -> idempotent replay.

    Preparation is not a business side effect, so a v3 recovery Run must be able
    to pack its own archived bytes. Every host gate stays in force: the channel
    refuses the operation unless the Run advertised v3, and the host still checks
    permission, source kind, digest provenance and the attempt budget.
    """
    from server.config import get_config

    (
        sessions,
        _uid,
        _pair,
        mid,
        origin_run,
        recovery_run,
        payload,
        _request,
        _result,
    ) = await _recovered_run(case)

    # 1) Tool surface: both the whitelist and the observer must let it through.
    assert "prepare_super_link_evidence" in RECOVERY_ALLOWED_TOOLS
    assert recovery_allows("prepare_super_link_evidence")
    c, _ = controller(
        task_kind="recovery",
        recovery_index=1,
        parent_run_id=str(origin_run),
        root_run_id=str(origin_run),
    )
    with scope_for(c):
        observer = HandoffObserver(c)
        ctx = turn_context(turn=1, max_turns=100)
        await observer.on_before_llm(ctx)
        assert await observer.on_tool_call(ctx, {"name": "prepare_super_link_evidence"}) is None

    # 2) The Run freezes v3 at dispatch, then packs the staged archive copy.
    monkeypatch.setattr(get_config(), "super_link_evidence_contract", 3)
    await runtime.prepare(recovery_run, None)
    contract = (await handoff.contract_from_worker(recovery_run, {}))["contract"]
    staged = f"recovery/{hashlib.sha256(payload).hexdigest()[:16]}-report.md"
    prepared = await runtime.prepare_from_worker(
        recovery_run,
        {
            "package_key": str(uuid.uuid4()),
            "declaration": "materials_support",
            "selections": [
                {
                    "source_kind": "recovery",
                    "ref": staged,
                    "mode": "quote",
                    "quote": payload.decode(),
                    "material_type": "excerpt",
                    "supports": "归档结论",
                }
            ],
            "note": "",
        },
    )
    assert prepared["ok"] is True

    # 3) Register v3 against that package, then replay the same request.
    args = {
        "recipient_id": contract["recipient_id"],
        "registration_key": str(uuid.uuid4()),
        "content": {
            "schema_version": 3,
            "body": "恢复交付：复用本方归档报告。",
            "declaration": "materials_support",
            "package": {
                "package_id": prepared["package_id"],
                "package_version": prepared["package_version"],
                "package_digest": prepared["package_digest"],
            },
        },
        "revises_message_id": str(mid),
    }
    first = await runtime.register_from_worker(recovery_run, args)
    second = await runtime.register_from_worker(recovery_run, args)
    assert second["message_id"] == first["message_id"]

    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkMessage)
                .where(sl.SuperLinkMessage.source_run_id == recovery_run)
            )
            == 1
        )
        message = await session.get(sl.SuperLinkMessage, uuid.UUID(first["message_id"]))
        assert message.content_json["schema_version"] == 3
        assert message.evidence_declaration == "materials_support"
        package = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        assert package.source_run_id == recovery_run
        # The replay neither re-packs nor re-charges the attempt budget.
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkEvidencePackage)
                .where(sl.SuperLinkEvidencePackage.source_run_id == recovery_run)
            )
            == 1
        )
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkExecution)) == 0
