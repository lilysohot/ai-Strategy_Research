"""Task 04, second slice: correction-chain thresholds and the two separate lanes.

``accept_feedback`` (automatic correction) is the only consumer that stops at
the threshold; ``accept_delivery`` (admission) keeps admitting ``pass``/``caveat``
so the last revision still reaches the Single side.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from server import store
from server.super_link import coordination, events, management, service, worker
from server.super_link import models as sl
from server.super_link.contracts import CollaborationError, DeliveryContent
from tests.test_super_link import make_run, published, registered
from tests.test_super_link_runtime import case as _case

case = _case


def _issues(*subjects: str) -> list[dict]:
    return [
        {
            "category": "claim_unsupported",
            "subject": subject,
            "statement": f"{subject} 缺少可核对的依据。",
            "blocking": True,
            "closure": f"补交与「{subject}」对应的材料。",
        }
        for subject in subjects
    ]


async def _pending(case, *, revises=None, body="Research"):
    """Register, publish and receive one delivery without reviewing it."""
    sessions, uid, pair = case
    binding = await make_run(sessions, uid, pair)
    extra = {"revises_message_id": revises} if revises is not None else {}
    message_id = await published(
        sessions,
        binding,
        pair.single_id,
        content=DeliveryContent(body=body, requests_execution=True),
        **extra,
    )
    async with sessions.begin() as session:
        await service.receive(session, message_id)
        await events.seal_changes(session)
    return binding, message_id


async def _delivered(case, *, revises=None, verdict="block", issues=None, body="Research"):
    """Register, publish, receive and review one delivery."""
    binding, message_id = await _pending(case, revises=revises, body=body)

    async def inspect(_):
        return coordination.Inspection.model_validate(
            {"verdict": verdict, "explanation": "证据不足", "issues": issues or []}
        )

    await coordination.inspect_delivery(message_id, inspect, reviewer="scripted")
    return binding, message_id


async def _chain(case, message_id):
    sessions, _, _ = case
    async with sessions() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        row = await session.get(
            sl.SuperLinkCorrectionChain,
            (message.space_id, message.correction_root_id or message.id),
        )
        assert row is not None
        return row.revisions, row.no_progress_streak, row.halted_reason


async def _patch_chain(case, message_id, **values):
    sessions, _, _ = case
    async with sessions.begin() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        row = await session.get(
            sl.SuperLinkCorrectionChain,
            (message.space_id, message.correction_root_id or message.id),
        )
        for key, value in values.items():
            setattr(row, key, value)


async def _record_gaps(case, message_id, subjects):
    """Judge progress for one review without going through the model call."""
    sessions, _, _ = case
    async with sessions.begin() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        review = sl.SuperLinkReview(
            message_id=message_id,
            content_sha256=message.content_sha256,
            goal_version=message.goal_version,
            verdict="block",
            explanation="证据不足",
            reviewer="scripted",
            attempt_count=1,
            issues_json=[
                {
                    **issue,
                    "issue_id": coordination.issue_identity(issue["category"], issue["subject"]),
                    "state": "open",
                }
                for issue in _issues(*subjects)
            ],
        )
        await coordination._record_chain_progress(session, message, review, datetime.now(UTC))


# — 计数时点 ————————————————————————————————————————————————


async def test_chain_counts_only_queued_runs_and_halts_at_the_limit(case):
    _, first = await _delivered(case, issues=_issues("毛利率口径"))
    revision_run = await coordination.accept_feedback(first)
    assert revision_run is not None
    assert await _chain(case, first) == (1, 0, None)

    # A replay returns the queued Run and must not charge a second revision.
    assert await coordination.accept_feedback(first) == revision_run
    assert (await _chain(case, first))[0] == 1

    # Two revisions already spent: the third queues and closes the chain.
    _, second = await _delivered(case, revises=first, issues=_issues("毛利率口径"))
    await _patch_chain(case, first, revisions=2)
    assert await coordination.accept_feedback(second) is not None
    assert await _chain(case, first) == (3, 1, "limit")


async def test_every_further_correction_is_refused_and_explained(case):
    _, first = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, first, revisions=3, halted_reason="limit")

    with pytest.raises(CollaborationError, match="correction_chain_halted"):
        await coordination.accept_feedback(first)

    # The refusal leaves the chain exactly as it was and creates no feedback run.
    sessions, _, _ = case
    async with sessions() as session:
        assert await session.get(sl.SuperLinkFeedback, first) is None
    assert await _chain(case, first) == (3, 0, "limit")


async def test_review_retries_never_consume_the_revision_budget(case):
    sessions, uid, pair = case
    binding = await make_run(sessions, uid, pair)
    message_id = await published(
        sessions,
        binding,
        pair.single_id,
        content=DeliveryContent(body="Research", requests_execution=True),
    )
    async with sessions.begin() as session:
        await service.receive(session, message_id)
        await events.seal_changes(session)

    async def failing(_):
        raise RuntimeError("provider unavailable")

    # A technical failure re-arms the reviewer; nothing is queued or charged.
    await coordination.inspect_delivery(message_id, failing, reviewer="scripted")

    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, message_id)
        assert review.failure_kind == "technical"
        assert review.retry_at is not None
        assert review.issues_json is None
        # No verdict was ever delivered, so the chain is not even created.
        assert (
            await session.scalar(
                select(sl.SuperLinkCorrectionChain).where(
                    sl.SuperLinkCorrectionChain.root_message_id == message_id
                )
            )
            is None
        )


# — 无进展判断 ————————————————————————————————————————————————


async def test_progress_requires_a_strict_subset_of_open_gaps(case):
    sessions, uid, pair = case
    _binding, first = await _delivered(case, issues=_issues("毛利率口径", "数据来源"))
    second = await registered(
        sessions,
        await make_run(sessions, uid, pair),
        pair.single_id,
        content=DeliveryContent(body="Rewritten body", requests_execution=True),
        revises_message_id=first,
    )

    # A rewritten body with the same gaps is not progress.
    await _record_gaps(case, second, ("毛利率口径", "数据来源"))
    assert await _chain(case, first) == (0, 1, None)
    # A renamed gap gets a new issue_id, which is still not progress.
    await _record_gaps(case, second, ("毛利率口径（重述）", "数据来源"))
    assert await _chain(case, first) == (0, 2, "no_progress")


async def test_a_strict_subset_resets_the_no_progress_streak(case):
    sessions, uid, pair = case
    _binding, first = await _delivered(case, issues=_issues("毛利率口径", "数据来源"))
    second = await registered(
        sessions,
        await make_run(sessions, uid, pair),
        pair.single_id,
        content=DeliveryContent(body="Follow-up", requests_execution=True),
        revises_message_id=first,
    )
    await _patch_chain(case, first, no_progress_streak=1)

    await _record_gaps(case, second, ("毛利率口径",))

    assert await _chain(case, first) == (0, 0, None)


# — 两条 lane 分离 ——————————————————————————————————————————


async def test_halted_chain_still_admits_a_passing_delivery(case):
    _binding, message_id = await _delivered(
        case, verdict="pass", issues=[], body="Final corrected delivery"
    )
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")

    admitted = await coordination.accept_delivery(message_id)
    assert admitted is not None
    assert await coordination.accept_delivery(message_id) == admitted
    assert await _chain(case, message_id) == (3, 0, "limit")


async def _clear_retry(case, message_id):
    """Skip the provider backoff so a second technical attempt can run."""
    sessions, _, _ = case
    async with sessions.begin() as session:
        row = await session.get(sl.SuperLinkReview, message_id)
        row.retry_at = datetime.now(UTC) - timedelta(seconds=1)


async def _always_fails(_):
    raise RuntimeError("provider unavailable")


async def test_technical_failures_on_a_revision_do_not_advance_the_chain(case):
    sessions, _, _ = case
    _binding, first = await _delivered(case, issues=_issues("毛利率口径", "数据来源"))
    before = await _chain(case, first)
    _revision_binding, second = await _pending(case, revises=first)

    await coordination.inspect_delivery(second, _always_fails, reviewer="scripted")
    assert await _chain(case, first) == before
    await _clear_retry(case, second)
    await coordination.inspect_delivery(second, _always_fails, reviewer="scripted")

    # Two failed inspections must not look like two rounds without progress.
    assert await _chain(case, first) == (0, 0, None)
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, second)
        assert review.failure_kind == "technical"
        assert review.attempt_count == 2
        assert review.retry_at is not None
        # A technical failure never invents a gap the executor could "fix".
        assert review.issues_json is None


async def test_a_valid_review_after_a_technical_failure_still_judges_progress(case):
    sessions, _, _ = case
    _binding, first = await _delivered(case, issues=_issues("毛利率口径", "数据来源"))
    _revision_binding, second = await _pending(case, revises=first)
    await coordination.inspect_delivery(second, _always_fails, reviewer="scripted")
    await _clear_retry(case, second)

    async def narrowing(_):
        return coordination.Inspection.model_validate(
            {"verdict": "block", "explanation": "只剩一处", "issues": _issues("毛利率口径")}
        )

    await coordination.inspect_delivery(second, narrowing, reviewer="scripted")

    assert await _chain(case, first) == (0, 0, None)
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, second)
        assert review.failure_kind == "business"
        assert [issue["subject"] for issue in review.issues_json] == ["毛利率口径"]


async def test_a_passing_revision_is_admitted_after_a_technical_failure(case):
    sessions, _, _ = case
    _binding, first = await _delivered(case, issues=_issues("毛利率口径"))
    _revision_binding, second = await _pending(case, revises=first, body="Corrected")
    await coordination.inspect_delivery(second, _always_fails, reviewer="scripted")
    await _clear_retry(case, second)

    async def passes(_):
        return coordination.Inspection(verdict="pass", explanation="材料与正文一致")

    await coordination.inspect_delivery(second, passes, reviewer="scripted")

    admitted = await coordination.accept_delivery(second)
    assert admitted is not None
    async with sessions() as session:
        assert (await session.get(sl.SuperLinkReview, second)).verdict == "pass"


async def test_a_parent_without_a_valid_review_is_not_a_progress_baseline(case):
    sessions, _, _ = case
    _binding, first = await _pending(case)
    await coordination.inspect_delivery(first, _always_fails, reviewer="scripted")

    async with sessions.begin() as session:
        parent = await session.get(sl.SuperLinkMessage, first)
        parent_review = await session.get(sl.SuperLinkReview, first)
        assert parent_review.failure_kind == "technical"
        # Registration refuses this revision (technical_recovery_required), so the
        # judge is exercised directly: it must not read a failed parent as a baseline.
        review = SimpleNamespace(
            verdict="block",
            issues_json=[
                {
                    **_issues("毛利率口径")[0],
                    "issue_id": coordination.issue_identity("claim_unsupported", "毛利率口径"),
                    "state": "open",
                }
            ],
        )
        child = SimpleNamespace(
            id=uuid.uuid4(),
            space_id=parent.space_id,
            correction_root_id=first,
            revises_message_id=first,
        )
        await coordination._record_chain_progress(session, child, review, datetime.now(UTC))

    assert await _chain(case, first) == (0, 0, None)


async def test_chain_state_survives_a_fresh_session(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await coordination.accept_feedback(message_id)

    # Re-read through a brand-new session, as a restarted coordinator would.
    async with store.get_sessionmaker()() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        row = await session.scalar(
            select(sl.SuperLinkCorrectionChain).where(
                sl.SuperLinkCorrectionChain.root_message_id == message.correction_root_id
            )
        )
        assert (row.revisions, row.no_progress_streak) == (1, 0)


# — 一次性补正额度 ——————————————————————————————————————————


async def _grant(case, message_id, *, key=None):
    _sessions, uid, pair = case
    return await management.recover(
        uid,
        pair.space_id,
        management.RecoveryRequest(
            action="correction_credit",
            idempotency_key=key or uuid.uuid4(),
            target_id=message_id,
            reason="人工确认再允许一次补正",
        ),
    )


async def _credits(case, message_id):
    sessions, _, _ = case
    async with sessions() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        chain = await session.get(
            sl.SuperLinkCorrectionChain,
            (message.space_id, message.correction_root_id or message.id),
        )
        return chain.correction_credits, chain.halted_reason


async def test_a_credit_is_capped_at_one_and_keeps_the_halt_reason(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")

    first = await _grant(case, message_id)
    assert (first["credited"], first["correction_credits"]) == (True, 1)
    assert first["halted_reason"] == "limit"

    # A second grant is a no-op, and granting never rewrites the stop history.
    second = await _grant(case, message_id)
    assert (second["credited"], second["correction_credits"]) == (False, 1)
    assert second["halted_reason"] == "limit"

    assert await _chain(case, message_id) == (3, 0, "limit")
    assert await _credits(case, message_id) == (1, "limit")


async def test_a_credit_admits_exactly_one_more_correction(case):
    _binding, first = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, first, revisions=3, halted_reason="limit")
    await _grant(case, first)

    run_id = await coordination.accept_feedback(first)
    assert run_id is not None
    # Consumed in the same transaction, the halt is cleared but the thresholds
    # are not reset: one credit buys exactly one dispatch.
    assert await _credits(case, first) == (0, None)
    assert await _chain(case, first) == (4, 0, None)

    # A replay of the same message returns the queued Run and spends nothing.
    assert await coordination.accept_feedback(first) == run_id
    assert await _credits(case, first) == (0, None)

    # The next correction needs a fresh credit.
    _revision_binding, second = await _delivered(case, revises=first, issues=_issues("毛利率口径"))
    with pytest.raises(CollaborationError, match="correction_chain_halted"):
        await coordination.accept_feedback(second)


async def test_a_failed_enqueue_refunds_the_credit(case, monkeypatch):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")
    await _grant(case, message_id)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(coordination, "enqueue_automatic", boom)
    with pytest.raises(RuntimeError, match="queue unavailable"):
        await coordination.accept_feedback(message_id)

    # Same transaction: no credit consumed, no revision charged, halt preserved.
    assert await _credits(case, message_id) == (1, "limit")
    assert await _chain(case, message_id) == (3, 0, "limit")


async def test_granting_requires_a_message_of_this_space(case):
    _sessions, uid, pair = case
    request = management.RecoveryRequest(
        action="correction_credit",
        idempotency_key=uuid.uuid4(),
        target_id=uuid.uuid4(),
        reason="不存在的目标",
    )
    with pytest.raises(CollaborationError, match="not_found"):
        await management.recover(uid, pair.space_id, request)


async def _resume_stamp(case, message_id):
    sessions, _, _ = case
    async with sessions() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        chain = await session.get(
            sl.SuperLinkCorrectionChain,
            (message.space_id, message.correction_root_id or message.id),
        )
        return chain.resumed_at


async def test_a_grant_wakes_a_feedback_the_dispatcher_had_blocked(case):
    """The real dispatcher, not accept_feedback, is what must recover."""
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")

    await worker.dispatch_feedback()
    sessions, _, _ = case
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert (feedback.held, feedback.error_code, feedback.run_id) == (
            True,
            "correction_chain_halted",
            None,
        )

    granted = await _grant(case, message_id)
    assert (granted["outcome"], granted["reopened"]) == ("correction_credit_granted", 1)
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert (feedback.held, feedback.error_code, feedback.retry_at) == (False, None, None)

    await worker.dispatch_feedback()
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert feedback.run_id is not None
    assert await _credits(case, message_id) == (0, None)
    assert (await _chain(case, message_id))[0] == 4


async def test_a_grant_does_not_release_other_holds(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")
    sessions, _, _ = case
    async with sessions.begin() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        if feedback is None:
            feedback = sl.SuperLinkFeedback(message_id=message_id, review_number=1)
            session.add(feedback)
        feedback.held, feedback.error_code, feedback.retry_at = True, "queue_full", None
        feedback.run_id = None

    granted = await _grant(case, message_id)
    assert granted["reopened"] == 0
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert (feedback.held, feedback.error_code) == (True, "queue_full")


async def test_a_repeat_grant_reports_present_and_is_recorded(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")

    first = await _grant(case, message_id)
    second = await _grant(case, message_id)
    assert first["outcome"] == "correction_credit_granted"
    assert second["outcome"] == "correction_credit_present"
    assert second["credited"] is False

    sessions, _, _ = case
    async with sessions() as session:
        stored = await session.get(
            sl.SuperLinkRecoveryAction, uuid.UUID(second["recovery_action_id"])
        )
        assert stored is not None
        assert stored.result_json["outcome"] == "correction_credit_present"
        assert stored.request_json["action"] == "correction_credit"


async def test_resumed_at_marks_the_consumed_credit_only(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")

    await _grant(case, message_id)
    assert await _resume_stamp(case, message_id) is None

    run_id = await coordination.accept_feedback(message_id)
    assert run_id is not None
    stamp = await _resume_stamp(case, message_id)
    assert stamp is not None

    # A replay returns the same Run and must not move the stamp.
    assert await coordination.accept_feedback(message_id) == run_id
    assert await _resume_stamp(case, message_id) == stamp


# — 发放与派发交错 ——————————————————————————————————————————


async def test_a_credit_granted_mid_dispatch_survives_the_late_refusal(case, monkeypatch):
    """The refusal and the row recording it are two different transactions."""
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")
    real = worker.accept_feedback

    async def interleaved(mid):
        try:
            return await real(mid)
        except CollaborationError:
            # Nothing is held yet, so the grant reopens nothing; the dispatcher
            # is about to persist a refusal the credit already invalidated.
            await _grant(case, mid)
            raise

    monkeypatch.setattr(worker, "accept_feedback", interleaved)
    await worker.dispatch_feedback()

    sessions, _, _ = case
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert (feedback.held, feedback.error_code, feedback.run_id) == (False, None, None)
    # The credit is untouched and still dispatchable, not stranded behind a hold.
    assert await _credits(case, message_id) == (1, "limit")

    monkeypatch.setattr(worker, "accept_feedback", real)
    await worker.dispatch_feedback()
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert feedback.run_id is not None
    assert await _credits(case, message_id) == (0, None)
    assert (await _chain(case, message_id))[0] == 4


async def test_a_credit_does_not_clear_a_refusal_of_another_cause(case, monkeypatch):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(case, message_id, revisions=3, halted_reason="limit")
    await _grant(case, message_id)

    async def refused(_):
        raise CollaborationError("automatic_run_limit")

    monkeypatch.setattr(worker, "accept_feedback", refused)
    await worker.dispatch_feedback()

    sessions, _, _ = case
    async with sessions() as session:
        feedback = await session.get(sl.SuperLinkFeedback, message_id)
        assert (feedback.held, feedback.error_code) == (True, "automatic_run_limit")
        assert feedback.run_id is None
    # The hold is real, so the credit simply waits for its own reason to clear.
    assert await _credits(case, message_id) == (1, "limit")


async def test_a_root_grant_reopening_a_revision_reports_that_revision(case):
    sessions, _, _ = case
    _binding, root = await _delivered(case, issues=_issues("毛利率口径"))
    _revision_binding, revision = await _delivered(case, revises=root, body="Rewritten")
    await _patch_chain(case, root, revisions=3, halted_reason="limit")

    await worker.dispatch_feedback()
    async with sessions() as session:
        assert (await session.get(sl.SuperLinkFeedback, root)).held is True
        assert (await session.get(sl.SuperLinkFeedback, revision)).held is True

    key = uuid.uuid4()
    granted = await _grant(case, root, key=key)
    assert granted["reopened"] == 2

    async with sessions() as session:
        messages = {mid: await session.get(sl.SuperLinkMessage, mid) for mid in (root, revision)}
        staged = {
            row.source_id: row
            for row in await session.scalars(
                select(sl.SuperLinkEvent).where(
                    sl.SuperLinkEvent.type == "sl.feedback.changed",
                    sl.SuperLinkEvent.change_key.in_(
                        [f"feedback:{mid}:credit:{key}" for mid in (root, revision)]
                    ),
                )
            )
        }
    assert set(staged) == {str(root), str(revision)}
    assert messages[root].source_run_id != messages[revision].source_run_id
    for mid in (root, revision):
        # Each event is attributed to the message it reopened, not the request.
        assert staged[str(mid)].run_id == messages[mid].source_run_id
        assert staged[str(mid)].participant_id == messages[mid].recipient_id


# — 投影：停止原因与可用额度 ————————————————————————————————


async def _status(case, message_id):
    sessions, _, _ = case
    async with sessions() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        return await management.delivery_status(session, message)


async def test_delivery_status_exposes_the_halt_reason_and_available_credit(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _patch_chain(
        case,
        message_id,
        revisions=3,
        halted_reason="limit",
        halted_at=datetime.now(UTC),
    )

    status = await _status(case, message_id)
    chain = status["correction_chain"]
    assert chain is not None
    assert (chain["revisions"], chain["revision_limit"]) == (3, 3)
    assert (chain["no_progress_streak"], chain["no_progress_limit"]) == (0, 2)
    assert chain["exhausted"] is True
    # A reader can tell "waiting for a human decision" from "stuck": the stop
    # reason, when it happened, and whether a credit is still available.
    assert chain["halted_reason"] == "limit"
    assert chain["halted_at"] is not None
    assert chain["correction_credits"] == 0
    # No credit, so no "there is another way" hint even though thresholds are hit.
    assert chain["correction_credit_available"] is False
    assert chain["resumed_at"] is None
    # A v1 delivery has no bound evidence; the projection says so explicitly.
    assert status["evidence"]["items"] == []
    assert status["evidence"]["legend"]

    await _grant(case, message_id)
    status = await _status(case, message_id)
    assert status["correction_chain"]["correction_credits"] == 1
    assert status["correction_chain"]["correction_credit_available"] is True
    # Granting makes the credit visible but never rewrites the stop history.
    assert status["correction_chain"]["halted_reason"] == "limit"

    # Once the credit buys its dispatch it stops being "available". Consuming it
    # is the designed resume, so the halt is cleared; "exhausted" still reflects
    # the threshold and the counters keep the history that matters.
    assert await coordination.accept_feedback(message_id) is not None
    status = await _status(case, message_id)
    assert status["correction_chain"]["correction_credits"] == 0
    assert status["correction_chain"]["correction_credit_available"] is False
    assert status["correction_chain"]["halted_reason"] is None
    assert status["correction_chain"]["exhausted"] is True


async def test_a_credit_on_a_chain_that_is_not_exhausted_is_not_advertised(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    await _grant(case, message_id)

    status = await _status(case, message_id)
    chain = status["correction_chain"]
    # Frozen derivation: credits > 0 AND exhausted. A credit on a chain that can
    # still revise normally is not "an extra dispatch you may use".
    assert chain["correction_credits"] == 1
    assert chain["exhausted"] is False
    assert chain["correction_credit_available"] is False


async def test_the_correction_request_only_offers_supported_reuse(case):
    _binding, message_id = await _delivered(case, issues=_issues("毛利率口径"))
    run_id = await coordination.accept_feedback(message_id)
    assert run_id is not None

    sessions, _, _ = case
    async with sessions() as session:
        run = await session.get(store.Run, run_id)
    # A missing attachment is not an order to re-collect everything, but reuse is
    # bounded by what the host actually supports: re-read an authorised source and
    # re-bind a new package. A registered package cannot be rebound, and citing
    # one's own rejected delivery is out of scope — the prompt must not imply it.
    assert "按受支持的来源重新读取" in run.prompt
    assert "并在本次交付内重新登记证据包" in run.prompt
    assert "已登记的包不能直接当作新交付的包再次绑定" in run.prompt
    assert "直接引用本方被驳回的交付正文不在支持范围内" in run.prompt
    assert "自主判断" in run.prompt
