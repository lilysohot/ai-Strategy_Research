"""Owner-scoped status projections and explicit, audited recovery commands."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from server import artifacts, store
from server.config import get_config, run_dir_for
from server.super_link import events, handoff, review_input
from server.super_link import models as sl
from server.super_link.contracts import CollaborationError
from server.super_link.coordination import (
    MAX_REVISIONS_PER_CHAIN,
    NO_PROGRESS_LIMIT,
    automatic_budget,
    chain_exhausted,
    enqueue_automatic,
)
from server.super_link.process_witness import group_is_gone


class RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "inspection_retry",
        "admission_retry",
        "feedback_retry",
        "finalization_retry",
        "abandon_finalization",
        "extend_budget",
        "handoff_retry",
        "correction_credit",
    ]
    idempotency_key: uuid.UUID
    target_id: uuid.UUID | None = None
    reason: str = Field(min_length=1, max_length=2000)
    additional_runs: int = Field(default=1, ge=1, le=100)
    expected_handoff_version: int | None = Field(default=None, ge=1)

    @field_validator("reason")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason_required")
        return value.strip()


async def owned_space(
    session: AsyncSession, user_id: uuid.UUID, space_id: uuid.UUID, *, lock: bool = False
) -> sl.SuperLinkSpace:
    query = select(sl.SuperLinkSpace).where(
        sl.SuperLinkSpace.id == space_id, sl.SuperLinkSpace.user_id == user_id
    )
    if lock:
        query = query.with_for_update()
    space = await session.scalar(query)
    owner = await session.get(store.User, user_id)
    if space is None or owner is None or owner.status != "active":
        raise CollaborationError("not_found")
    return space


async def participant_session_ids(
    session: AsyncSession, space_id: uuid.UUID
) -> list[uuid.UUID]:
    """Participant sessions whose live output belongs to this space (SSE-T05)."""

    return list(
        await session.scalars(
            select(sl.SuperLinkParticipant.session_id).where(
                sl.SuperLinkParticipant.space_id == space_id
            )
        )
    )


def _next_limit(count: int) -> int:
    if count >= 20:
        raise CollaborationError("recovery_limit_exhausted")
    return min(20, count + 3)


_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_name(value: str) -> str:
    return (_UNSAFE_NAME.sub("-", value).strip("-._")[:80] or "evidence").lower()


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _staged_relative(item: dict[str, str]) -> Path:
    """Deterministic name so the prompt can name a path before the Run exists."""
    return Path("recovery") / f"{item['sha256'][:16]}-{_safe_name(Path(item['rel_path']).name)}"


def _stage_plan(manifest: list[dict[str, str]]) -> list[dict[str, str]]:
    return [
        {
            "path": f"/inputs/{_staged_relative(item).as_posix()}",
            "sha256": item["sha256"],
            "source_rel_path": item["rel_path"],
        }
        for item in manifest
    ]


def _stage_inputs(
    origin_hex: str,
    target_hex: str,
    plan: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Copy verified origin outputs into the recovery Run's read-only /inputs.

    The database digest is re-checked against the bytes on disk *and* against
    what gets written, so a mutated or swapped file cannot enter the new Run.
    """
    target_root = run_dir_for(target_hex) / "inputs"
    for item in plan:
        source = artifacts.resolve_artifact_path(origin_hex, item["source_rel_path"])
        if source is None or not source.is_file():
            raise CollaborationError("recovery_evidence_missing")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise CollaborationError("recovery_evidence_mutated")
        destination = target_root / Path(item["path"]).relative_to("/inputs")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        if _sha256_path(destination) != item["sha256"]:
            raise CollaborationError("recovery_evidence_mutated")
    return plan


async def _recovery_evidence(session: AsyncSession, run: store.Run) -> list[dict[str, str]]:
    """Verify the origin's own continuity and outputs before reusing them.

    A recovery Run may reference its own archived results only. Missing or
    mutated evidence is an explicit failure, never an invitation to claim the
    old material is still current, and never a grant to read the peer's tree.
    """
    source = await session.get(store.RunContextSource, run.id)
    if (
        source is None
        or source.session_id != run.session_id
        or source.pipeline_id != run.pipeline_id
        or not source.native_payload
        or hashlib.sha256(source.native_payload.encode()).hexdigest() != source.native_sha256
    ):
        raise CollaborationError("recovery_evidence_unavailable")
    rows = list(
        await session.scalars(
            select(store.Artifact)
            .where(store.Artifact.run_id == run.id)
            .order_by(store.Artifact.rel_path)
            .limit(20)
        )
    )
    manifest: list[dict[str, str]] = []
    for row in rows:
        path = artifacts.resolve_artifact_path(run.id.hex, row.rel_path)
        if path is None or not await asyncio.to_thread(path.is_file):
            raise CollaborationError("recovery_evidence_missing")
        actual = await asyncio.to_thread(_sha256_path, path)
        if row.sha256 and actual != row.sha256:
            raise CollaborationError("recovery_evidence_mutated")
        manifest.append({"rel_path": row.rel_path, "sha256": actual})
    return manifest


async def _reject_stale_obligation(
    session: AsyncSession, origin: sl.SuperLinkHandoff
) -> None:
    """A correction obligation dies once its review has moved on.

    A newer attempt, a ``pass`` verdict or a review at another goal version means
    the missing revision is no longer owed; reviving it would re-open a settled
    requirement and could overwrite a newer assessment.
    """
    if origin.expected_relation != "revision" or origin.source_message_id is None:
        return
    review = await session.get(sl.SuperLinkReview, origin.source_message_id)
    if (
        review is None
        or review.attempt_count != origin.review_number
        or review.goal_version != origin.goal_version
        or review.verdict not in {"block", "incomplete"}
        or review.lease_until is not None
    ):
        raise CollaborationError("stale_handoff_obligation")


async def _handoff_retry(
    session: AsyncSession,
    space: sl.SuperLinkSpace,
    request: RecoveryRequest,
    space_id: uuid.UUID,
) -> dict:
    """Create one bounded recovery Run from a missing/registration_failed obligation."""
    run = await session.get(store.Run, request.target_id) if request.target_id else None
    origin = await handoff.for_run(session, run.id) if run is not None else None
    member = (
        await session.get(sl.SuperLinkParticipant, origin.participant_id)
        if origin is not None
        else None
    )
    finalization = (
        await session.get(sl.SuperLinkFinalization, run.id, with_for_update=True)
        if run is not None
        else None
    )
    if (
        run is None
        or origin is None
        or member is None
        or member.space_id != space_id
        or run.session_id != member.session_id
    ):
        raise CollaborationError("not_found")
    if origin.obligation != "resolve_handoff" or origin.outcome not in handoff.RECOVERABLE:
        raise CollaborationError("handoff_not_recoverable")
    if origin.recovery_index >= origin.recovery_limit:
        raise CollaborationError("recovery_limit_exhausted")
    if space.paused or space.control_state != "active":
        raise CollaborationError("space_not_active")
    if (
        run.status in {"queued", "running"}
        or finalization is None
        or finalization.state not in {"ready", "failed"}
        or (
            finalization.worker_exited_at is None
            and not await asyncio.to_thread(group_is_gone, finalization.process_identity)
        )
    ):
        raise CollaborationError("run_not_recoverable")
    if origin.goal_version != space.goal_version:
        raise CollaborationError("stale_goal")
    if (
        request.expected_handoff_version is not None
        and request.expected_handoff_version != origin.outcome_version
    ):
        raise CollaborationError("stale_handoff_version")
    existing = await session.scalar(
        select(sl.SuperLinkHandoff.run_id).where(
            sl.SuperLinkHandoff.root_run_id == origin.root_run_id,
            sl.SuperLinkHandoff.recovery_index > 0,
        )
    )
    if existing is not None:
        raise CollaborationError("handoff_recovery_exists")
    await _reject_stale_obligation(session, origin)
    evidence = await _recovery_evidence(session, run)
    plan = _stage_plan(evidence)
    used, limit = await automatic_budget(session, space)
    if used >= limit:
        raise CollaborationError("automatic_run_limit")
    prompt = (
        "Super-link 交接恢复任务。上一轮研究已结束，但该义务没有登记回执，也没有明确结束/异议。"
        "请复用本方既有成果，按恢复契约登记一次新的正式交付（补正时 revises_message_id 指向"
        "契约给出的原交付），不得重审旧消息冒充新交付，不得重复已产生副作用的业务操作，"
        "也不得把旧证据声称仍然最新；时点差异须明确。若证据不足或不再适用，使用结构化"
        "结束/异议，不要继续消耗预算。\n"
        + json.dumps(
            {
                "origin_run_id": str(run.id),
                "obligation_outcome": origin.outcome,
                "outcome_version": origin.outcome_version,
                "source_message_id": (
                    str(origin.source_message_id) if origin.source_message_id else None
                ),
                "review_number": origin.review_number,
                "expected_relation": origin.expected_relation,
                "recoverable_evidence": plan,
                "note": "证据为本方本轮归档快照，已按哈希复制到只读输入；引用前核对哈希与时点。",
            },
            ensure_ascii=False,
        )
    )
    run_id = await enqueue_automatic(
        session,
        space,
        member,
        prompt,
        seed=handoff.recovery_seed(origin),
        root_run_id=origin.root_run_id,
    )
    # Files land before this transaction commits, so the worker cannot start
    # with the manifest pointing at staged paths that do not exist yet.
    await asyncio.to_thread(_stage_inputs, run.id.hex, run_id.hex, plan)
    return {
        "outcome": "recovery_scheduled",
        "run_id": str(run_id),
        "origin_run_id": str(run.id),
        "recovery_index": 1,
        "evidence_count": len(evidence),
    }


async def recover(user_id: uuid.UUID, space_id: uuid.UUID, request: RecoveryRequest) -> dict:
    """No action approves a delivery, forges a successful exit or rewinds continuity."""
    if not get_config().super_link_enabled or get_config().restore_mode:
        raise CollaborationError("recovery_unavailable")
    command = request.model_dump(mode="json")
    async with store.get_sessionmaker().begin() as session:
        space = await owned_space(session, user_id, space_id, lock=True)
        old = await session.scalar(
            select(sl.SuperLinkRecoveryAction).where(
                sl.SuperLinkRecoveryAction.space_id == space_id,
                sl.SuperLinkRecoveryAction.idempotency_key == request.idempotency_key,
            )
        )
        if old is not None:
            if old.request_json != command:
                raise CollaborationError("idempotency_conflict")
            return old.result_json
        now = datetime.now(UTC)
        result: dict = {
            "action": request.action,
            "target_id": str(request.target_id) if request.target_id else None,
        }
        if request.action == "extend_budget":
            if request.target_id is not None:
                raise CollaborationError("unexpected_target")
            used, limit = await automatic_budget(session, space)
            new_limit = limit + request.additional_runs
            if new_limit > 1000:
                raise CollaborationError("budget_ceiling")
            space.automatic_run_limit = new_limit
            mids = select(sl.SuperLinkMessage.id).where(sl.SuperLinkMessage.space_id == space_id)
            released_reviews = cast(
                CursorResult,
                await session.execute(
                    update(sl.SuperLinkReview)
                    .where(
                        sl.SuperLinkReview.message_id.in_(mids),
                        sl.SuperLinkReview.admission_error == "automatic_run_limit",
                    )
                    .values(admission_held=False, admission_retry_at=None)
                ),
            )
            released_feedback = cast(
                CursorResult,
                await session.execute(
                    update(sl.SuperLinkFeedback)
                    .where(
                        sl.SuperLinkFeedback.message_id.in_(mids),
                        sl.SuperLinkFeedback.error_code == "automatic_run_limit",
                    )
                    .values(held=False, retry_at=None)
                ),
            )
            result.update(before_limit=limit, limit=new_limit, used=used)
            await events.stage_for_space(
                session,
                space_id,
                type="sl.space.budget_changed",
                change_key=f"space:{space_id}:budget:{request.idempotency_key}",
                data={
                    "limit": new_limit,
                    "used": used,
                    "remaining": max(0, new_limit - used),
                    "affected_holds": max(0, released_reviews.rowcount)
                    + max(0, released_feedback.rowcount),
                },
                invalidate=("space", "deliveries", "runs", "actions", "interventions"),
                source_kind="space",
                source_id=str(space_id),
            )
        elif request.action == "correction_credit":
            message = (
                await session.get(sl.SuperLinkMessage, request.target_id)
                if request.target_id
                else None
            )
            if message is None or message.space_id != space_id:
                raise CollaborationError("not_found")
            root = message.correction_root_id or message.id
            chain = await session.get(
                sl.SuperLinkCorrectionChain, (space_id, root), with_for_update=True
            )
            if chain is None:
                raise CollaborationError("not_found")
            # One credit per chain, and a repeat is a no-op. ``halted_*`` records
            # why correction stopped, so granting never rewrites it.
            granted = chain.correction_credits < 1
            if granted:
                chain.correction_credits = 1
            reopened: list[sl.SuperLinkFeedback] = []
            if granted:
                # A halt the dispatcher already saw is not a dead end: reopen the
                # rows *this reason* blocked. Holds from any other cause, already
                # dispatched rows and exhausted attempt budgets stay untouched.
                reopened = list(
                    await session.scalars(
                        select(sl.SuperLinkFeedback)
                        .join(
                            sl.SuperLinkMessage,
                            sl.SuperLinkMessage.id == sl.SuperLinkFeedback.message_id,
                        )
                        .where(
                            sl.SuperLinkMessage.space_id == space_id,
                            or_(
                                sl.SuperLinkMessage.correction_root_id == root,
                                sl.SuperLinkMessage.id == root,
                            ),
                            sl.SuperLinkFeedback.run_id.is_(None),
                            sl.SuperLinkFeedback.held.is_(True),
                            sl.SuperLinkFeedback.error_code == "correction_chain_halted",
                            sl.SuperLinkFeedback.attempts < sl.SuperLinkFeedback.attempt_limit,
                        )
                        .with_for_update()
                    )
                )
                for feedback in reopened:
                    # Attribution belongs to the row being reopened. The grant may
                    # target the chain root while it wakes a revision's feedback,
                    # and that revision's Run is not the request target's Run.
                    owner = await session.get(sl.SuperLinkMessage, feedback.message_id)
                    feedback.held, feedback.retry_at, feedback.error_code = False, None, None
                    await events.stage_for_space(
                        session,
                        space_id,
                        type="sl.feedback.changed",
                        change_key=(
                            f"feedback:{feedback.message_id}:credit:{request.idempotency_key}"
                        ),
                        data={
                            "message_id": str(feedback.message_id),
                            "review_number": feedback.review_number,
                            "run_id": None,
                            "attempts": feedback.attempts,
                            "error_code": None,
                            "credit_granted": True,
                        },
                        invalidate=("deliveries", "runs", "actions"),
                        source_kind="delivery",
                        source_id=str(feedback.message_id),
                        participant_id=owner.recipient_id if owner else None,
                        run_id=owner.source_run_id if owner else None,
                    )
            result.update(
                credited=granted,
                outcome="correction_credit_granted" if granted else "correction_credit_present",
                correction_credits=chain.correction_credits,
                root_message_id=str(root),
                halted_reason=chain.halted_reason,
                reopened=len(reopened),
            )
        elif request.action == "handoff_retry":
            result.update(await _handoff_retry(session, space, request, space_id))
        elif request.action in {"finalization_retry", "abandon_finalization"}:
            run = await session.get(store.Run, request.target_id) if request.target_id else None
            member = (
                await session.scalar(
                    select(sl.SuperLinkParticipant).where(
                        sl.SuperLinkParticipant.session_id == run.session_id,
                        sl.SuperLinkParticipant.space_id == space_id,
                    )
                )
                if run
                else None
            )
            row = (
                await session.get(sl.SuperLinkFinalization, request.target_id, with_for_update=True)
                if member
                else None
            )
            if run is None or member is None or row is None:
                raise CollaborationError("not_found")
            if run.status in {"queued", "running"} or row.state in {"ready", "failed"}:
                raise CollaborationError("run_not_recoverable")
            if request.action == "abandon_finalization":
                if row.worker_exited_at is None and not await asyncio.to_thread(
                    group_is_gone, row.process_identity
                ):
                    raise CollaborationError("worker_exit_unverified")
                row.state, row.error_code, row.retry_at = "failed", "owner_abandoned", None
                result["outcome"] = "abandoned_not_published"
            else:
                if row.worker_exited_at is None:
                    raise CollaborationError("worker_exit_unverified")
                if row.exit_code != 0 or run.status != "completed":
                    raise CollaborationError("source_run_not_complete")
                row.recovery_limit = _next_limit(row.recovery_attempts)
                row.retry_at = now
                result.update(
                    outcome="recovery_scheduled",
                    attempts=row.recovery_attempts,
                    limit=row.recovery_limit,
                )
            await events.stage_for_space(
                session,
                space_id,
                type="sl.finalization.changed",
                change_key=f"finalization:{row.run_id}:action:{request.idempotency_key}",
                data={
                    "state": row.state,
                    "worker_exited": row.worker_exited_at is not None,
                    "exit_code": row.exit_code,
                    "error_code": row.error_code,
                    "recovery_attempts": row.recovery_attempts,
                },
                invalidate=("runs", "deliveries", "actions"),
                source_kind="run",
                source_id=str(row.run_id),
                participant_id=member.id,
                session_id=run.session_id,
                run_id=row.run_id,
            )
        else:
            message = (
                await session.get(sl.SuperLinkMessage, request.target_id)
                if request.target_id
                else None
            )
            if message is None or message.space_id != space_id:
                raise CollaborationError("not_found")
            from server.super_link.controls import delivery_cancelled

            if delivery_cancelled(space, message):
                raise CollaborationError("delivery_cancelled")
            review = await session.get(sl.SuperLinkReview, message.id, with_for_update=True)
            if review is None:
                raise CollaborationError("inspection_not_started")
            if request.action == "inspection_retry":
                if review.lease_until and review.lease_until.replace(tzinfo=UTC) > now:
                    raise CollaborationError("inspection_in_progress")
                expired = review.lease_until is not None
                if review.verdict != "incomplete" or (
                    not expired and review.failure_kind not in {"technical", "configuration"}
                ):
                    raise CollaborationError("revision_required")
                if expired:
                    attempt = await session.get(
                        sl.SuperLinkReviewAttempt, (message.id, review.attempt_count)
                    )
                    if attempt and attempt.finished_at is None:
                        attempt.finished_at, attempt.failure_kind = now, "technical"
                        attempt.explanation = "inspection_lease_expired"
                review.attempt_limit = _next_limit(review.attempt_count)
                review.failure_kind, review.lease_until, review.retry_at = "technical", None, now
                result.update(
                    outcome="inspection_scheduled",
                    attempts=review.attempt_count,
                    limit=review.attempt_limit,
                )
                await events.stage_for_space(
                    session,
                    space_id,
                    type="sl.review.changed",
                    change_key=f"review:{message.id}:action:{request.idempotency_key}",
                    data={
                        "attempt": review.attempt_count,
                        "verdict": review.verdict,
                        "failure_kind": "technical",
                        "retry_scheduled": True,
                    },
                    invalidate=("deliveries", "actions"),
                    source_kind="delivery",
                    source_id=str(message.id),
                    participant_id=message.recipient_id,
                    run_id=message.source_run_id,
                )
            elif request.action == "admission_retry":
                if await session.get(sl.SuperLinkExecution, message.id) is not None:
                    raise CollaborationError("already_accepted")
                if review.verdict not in {"pass", "caveat"}:
                    raise CollaborationError("inspection_not_passed")
                if review.admission_error not in {
                    "admission_failed",
                    "automatic_run_limit",
                    "queue_full",
                    "admission_held",
                }:
                    raise CollaborationError("admission_not_retryable")
                used, limit = await automatic_budget(session, space)
                if used >= limit:
                    raise CollaborationError("automatic_run_limit")
                review.admission_limit = _next_limit(review.admission_attempts)
                review.admission_held, review.admission_retry_at = False, now
                result["outcome"] = "admission_scheduled"
                await events.stage_for_space(
                    session,
                    space_id,
                    type="sl.admission.changed",
                    change_key=f"admission:{message.id}:action:{request.idempotency_key}",
                    data={
                        "message_id": str(message.id),
                        "run_id": None,
                        "attempts": review.admission_attempts,
                        "held": False,
                        "error_code": review.admission_error,
                    },
                    invalidate=("deliveries", "runs", "actions"),
                    source_kind="delivery",
                    source_id=str(message.id),
                    participant_id=message.recipient_id,
                    run_id=message.source_run_id,
                )
            elif request.action == "feedback_retry":
                feedback = await session.get(sl.SuperLinkFeedback, message.id, with_for_update=True)
                if feedback is None or feedback.run_id is not None:
                    raise CollaborationError("feedback_not_retryable")
                used, limit = await automatic_budget(session, space)
                if used >= limit:
                    raise CollaborationError("automatic_run_limit")
                feedback.attempt_limit = _next_limit(feedback.attempts)
                feedback.held, feedback.retry_at = False, now
                result["outcome"] = "feedback_scheduled"
                await events.stage_for_space(
                    session,
                    space_id,
                    type="sl.feedback.changed",
                    change_key=f"feedback:{message.id}:action:{request.idempotency_key}",
                    data={
                        "message_id": str(message.id),
                        "review_number": feedback.review_number,
                        "run_id": None,
                        "attempts": feedback.attempts,
                        "error_code": feedback.error_code,
                    },
                    invalidate=("deliveries", "runs", "actions"),
                    source_kind="delivery",
                    source_id=str(message.id),
                    participant_id=message.recipient_id,
                    run_id=message.source_run_id,
                )
        action_id = uuid.uuid4()
        result["recovery_action_id"] = str(action_id)
        session.add(
            sl.SuperLinkRecoveryAction(
                id=action_id,
                space_id=space_id,
                user_id=user_id,
                idempotency_key=request.idempotency_key,
                request_json=command,
                result_json=result,
            )
        )
        await events.stage_for_space(
            session,
            space_id,
            type="sl.action.recorded",
            change_key=f"action:{space_id}:{request.idempotency_key}",
            data={
                "action": request.action,
                "target_id": str(request.target_id) if request.target_id else None,
                "outcome": result.get("outcome", "budget_extended"),
            },
            invalidate=("space", "deliveries", "runs", "actions", "interventions"),
            source_kind="space",
            source_id=str(space_id),
        )
        await events.seal_changes(session)
        return result


def _time(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


async def run_status(session: AsyncSession, run_id: uuid.UUID | None) -> dict | None:
    run = await session.get(store.Run, run_id) if run_id else None
    if run is None:
        return None
    final = await session.get(sl.SuperLinkFinalization, run.id)
    dispatch = await session.scalar(
        select(store.RunDispatch).where(store.RunDispatch.run_id == run.id)
    )
    contract = await session.get(sl.SuperLinkHandoff, run.id)
    space = await session.get(sl.SuperLinkSpace, contract.space_id) if contract else None
    return {
        "run_id": str(run.id),
        "session_id": str(run.session_id),
        "status": run.status,
        "pipeline_id": run.pipeline_id,
        "created_at": _time(run.created_at),
        "finished_at": _time(run.finished_at),
        "model_snapshot": run.llm_snapshot_json,
        "dispatch": {
            "status": dispatch.status,
            "attempt": dispatch.attempt,
            "retry_at": _time(dispatch.next_attempt_at),
            "error": dispatch.last_error,
        }
        if dispatch
        else None,
        "finalization": {
            "state": final.state,
            "error": final.error_code,
            "exit_witness": final.worker_exited_at is not None,
            "process_identity_available": final.process_identity is not None,
            "retry_at": _time(final.retry_at),
            "attempts": final.recovery_attempts,
            "limit": final.recovery_limit,
        }
        if final
        else None,
        # Technical state and business outcome are separate facts. A missing row
        # is undetermined (legacy), never a successful handoff.
        "handoff": (
            handoff.projection(contract, space=space)
            if contract is not None
            else dict(handoff.LEGACY_PROJECTION)
        ),
    }


def _evidence_projection(row: sl.SuperLinkEvidence) -> dict:
    """One bound evidence item, metadata only.

    The status payload also travels in SSE frames, so the bounded text stays out
    of it (it is read through the authenticated detail path). Field names and
    semantics are the ones ``review_input.evidence_item`` sends the reviewer, so
    the page and the reviewer cannot describe the same tag differently.
    """
    return {
        "name": row.rel_path,
        "sha256": row.sha256,
        "material_type": row.material_type,
        "source_kind": row.source_kind,
        "source_ref": row.source_ref,
        "attests": [tag for tag in (row.attests or "").split(",") if tag],
        "source_message_id": str(row.source_message_id) if row.source_message_id else None,
        "source_run_id": str(row.source_run_id) if row.source_run_id else None,
        "verification_status": row.verification_status,
        "verification_scope": row.verification_scope_json,
        "locator": row.locator_json,
        "collected_at": _time(row.collected_at),
        "source_time": _time(row.source_time),
        "source_time_unknown": row.source_time_unknown,
        "supports": row.supports,
    }


async def delivery_status(
    session: AsyncSession, message: sl.SuperLinkMessage, *, detail: bool = False
) -> dict:
    source = await run_status(session, message.source_run_id)
    receipt = await session.get(sl.SuperLinkReceipt, message.id)
    outbox = await session.get(sl.SuperLinkOutbox, message.id)
    review = await session.get(sl.SuperLinkReview, message.id)
    execution = await session.get(sl.SuperLinkExecution, message.id)
    feedback = await session.get(sl.SuperLinkFeedback, message.id)
    recipient_run = await run_status(session, execution.run_id if execution else None)
    feedback_run = await run_status(session, feedback.run_id if feedback else None)
    phase = "registered"
    if message.state == "registered" and source and source["finalization"]:
        final = source["finalization"]
        phase = (
            "source_failed"
            if final["state"] == "failed"
            else (
                "awaiting_exit"
                if not final["exit_witness"]
                else (
                    "finalization_exhausted"
                    if final["attempts"] >= final["limit"]
                    else "finalizing"
                )
            )
        )
    elif message.state == "published":
        phase = "awaiting_receipt" if receipt is None else "awaiting_inspection"
        if outbox and outbox.state == "quarantined":
            phase = "transport_blocked"
        if review:
            if review.lease_until:
                phase = "inspecting"
            elif review.verdict in {"block", "incomplete"}:
                phase = "correction_required"
                if review.failure_kind == "technical":
                    phase = (
                        "inspection_retry"
                        if review.attempt_count < review.attempt_limit
                        else "inspection_exhausted"
                    )
                elif review.failure_kind == "configuration":
                    phase = "inspection_configuration_required"
            elif not message.content_json.get("requests_execution"):
                phase = "informational_available"
            else:
                phase = "admission_held" if review.admission_held else "awaiting_admission"
        if recipient_run:
            phase = "execution_" + recipient_run["status"]
            if (
                recipient_run["status"] == "completed"
                and recipient_run["finalization"]
                and recipient_run["finalization"]["state"] != "ready"
            ):
                phase = "execution_finalizing"
    correction: dict | None = None
    if feedback is not None and feedback_run is not None:
        correction = {
            "review_number": feedback.review_number,
            "run": feedback_run,
            "handoff": feedback_run["handoff"],
        }
        outcome = (feedback_run["handoff"] or {}).get("outcome")
        if feedback_run["status"] == "running":
            phase = "correction_running"
        elif feedback_run["status"] == "queued":
            # Queued work keeps the existing "correction required" reading; only
            # a finished Run can change what the delivery itself means.
            phase = "correction_required"
        elif outcome in {"missing", "registration_failed"}:
            # Research ended, the revision was never registered: show that fact
            # instead of an indefinite "correcting" state.
            phase = "correction_ended_without_delivery"
        elif outcome in {"ended", "objection_recorded"}:
            phase = f"correction_{outcome}"
        elif outcome == "registered" and phase == "correction_required":
            phase = "revision_registered"
    elif phase == "correction_required":
        revision = await session.scalar(
            select(sl.SuperLinkMessage.id)
            .where(sl.SuperLinkMessage.revises_message_id == message.id)
            .limit(1)
        )
        if revision is not None:
            phase = "revision_registered"
    from server.super_link.controls import delivery_cancelled

    space = await session.get(sl.SuperLinkSpace, message.space_id)
    if space and delivery_cancelled(space, message) and recipient_run is None:
        phase = "cancelled_by_stop"
    evidence_rows = list(
        await session.scalars(
            select(sl.SuperLinkEvidence)
            .where(sl.SuperLinkEvidence.message_id == message.id)
            .order_by(sl.SuperLinkEvidence.rel_path)
        )
    )
    # A revision inherits its chain root; a first delivery roots itself.
    root_id = message.correction_root_id or message.id
    chain = await session.get(sl.SuperLinkCorrectionChain, (message.space_id, root_id))
    result = {
        "message_id": str(message.id),
        "space_id": str(message.space_id),
        "phase": phase,
        "sender_id": str(message.sender_id),
        "recipient_id": str(message.recipient_id),
        "request_id": str(message.request_id),
        "in_reply_to": str(message.in_reply_to) if message.in_reply_to else None,
        "revises_message_id": str(message.revises_message_id)
        if message.revises_message_id
        else None,
        "goal_version": message.goal_version,
        "content_sha256": message.content_sha256,
        "published_at": _time(message.published_at),
        "created_at": _time(message.created_at),
        "received_at": _time(receipt.received_at) if receipt else None,
        "transport_error": outbox.error_code if outbox else None,
        "source_run": source,
        "recipient_run": recipient_run,
        "inspection": {
            # Separate the inspection lifecycle from its verdict. "incomplete"
            # is also the placeholder while the model is still evaluating.
            "state": (
                "running"
                if review.lease_until and review.lease_until.replace(tzinfo=UTC) > datetime.now(UTC)
                else "recovering"
                if review.lease_until
                else "pending"
                if review.attempt_count == 0 and review.explanation == "inspection_pending"
                else "completed"
            ),
            "verdict": review.verdict,
            "explanation": review.explanation,
            "failure_kind": review.failure_kind,
            "attempts": review.attempt_count,
            "limit": review.attempt_limit,
            "retry_at": _time(review.retry_at),
            "lease_until": _time(review.lease_until),
            "admission_error": review.admission_error,
            "admission_retry_at": _time(review.admission_retry_at),
            "admission_attempts": review.admission_attempts,
            "admission_limit": review.admission_limit,
        }
        if review
        else None,
        "feedback": {
            "review_number": feedback.review_number,
            "run": feedback_run,
            "error": feedback.error_code,
            "retry_at": _time(feedback.retry_at),
            "held": feedback.held,
            "attempts": feedback.attempts,
            "limit": feedback.attempt_limit,
        }
        if feedback
        else None,
        "correction": correction,
        # Provenance, never a "verified" collapse: the same tags and the same
        # fixed legend the reviewer reads, without the bound text.
        "evidence": {
            "contract": f"v{message.content_json.get('schema_version', 1)}",
            "items": [_evidence_projection(row) for row in evidence_rows],
            "legend": review_input.EVIDENCE_LEGEND,
        },
        # Why automatic correction stopped, and whether a human credit is still
        # available: the two facts a reader needs to tell "waiting" from "stuck".
        "correction_chain": (
            {
                "root_message_id": str(root_id),
                "revisions": chain.revisions,
                "revision_limit": MAX_REVISIONS_PER_CHAIN,
                "no_progress_streak": chain.no_progress_streak,
                "no_progress_limit": NO_PROGRESS_LIMIT,
                "exhausted": chain_exhausted(chain),
                # Frozen derivation: only a credit on an exhausted chain buys a
                # dispatch. Showing it separately stops "credit granted" from
                # being read as "still blocked".
                "correction_credit_available": bool(
                    chain.correction_credits > 0 and chain_exhausted(chain)
                ),
                "halted_reason": chain.halted_reason,
                "halted_at": _time(chain.halted_at),
                "correction_credits": chain.correction_credits,
                "resumed_at": _time(chain.resumed_at),
            }
            if chain is not None
            else None
        ),
    }
    if detail:
        result["content"] = message.content_json
        result["attempts"] = [
            {
                "number": a.number,
                "reviewer": a.reviewer,
                "input": a.input_json,
                "model_snapshot": a.model_snapshot,
                "verdict": a.verdict,
                "explanation": a.explanation,
                "failure_kind": a.failure_kind,
                "started_at": _time(a.started_at),
                "finished_at": _time(a.finished_at),
                "state": (
                    "completed"
                    if a.finished_at
                    else "running"
                    if review
                    and a.number == review.attempt_count
                    and result["inspection"]["state"] == "running"
                    else "interrupted"
                ),
            }
            for a in await session.scalars(
                select(sl.SuperLinkReviewAttempt)
                .where(sl.SuperLinkReviewAttempt.message_id == message.id)
                .order_by(sl.SuperLinkReviewAttempt.number)
            )
        ]
        result["revisions"] = [
            str(mid)
            for mid in await session.scalars(
                select(sl.SuperLinkMessage.id)
                .where(sl.SuperLinkMessage.revises_message_id == message.id)
                .order_by(sl.SuperLinkMessage.created_at, sl.SuperLinkMessage.id)
            )
        ]
    return result
