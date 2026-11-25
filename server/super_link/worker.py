"""Opt-in recovery/transport/inspection coordinator, separate from agent loops."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast
from urllib.parse import urlparse

from openai import AsyncOpenAI
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from frontier_agent.infra.llm_egress import assert_local_endpoint
from server import artifacts, store
from server.config import get_config
from server.super_link import events, review_input
from server.super_link import models as sl
from server.super_link.contracts import CollaborationError
from server.super_link.coordination import (
    Inspection,
    InspectorEmptyContent,
    accept_delivery,
    accept_feedback,
    inspect_delivery,
)
from server.super_link.handoff import settle_pending as settle_pending_handoffs
from server.super_link.process_witness import group_is_gone
from server.super_link.runtime import finalize
from server.super_link.transport import Delivery

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletionMessageParam

    from frontier_agent.infra.config import FrontierAgentConfig
    from server.orchestrator import Orchestrator

logger = logging.getLogger(__name__)


async def _bound_credentials(
    target: review_input.ReviewTarget,
    owner_id: uuid.UUID,
    agent_config: Callable[[], FrontierAgentConfig],
) -> dict[str, str]:
    """Credentials of the config this request's budget was measured for.

    The frozen ``config_id`` decides the source: switching the user's default to
    another config cannot swap the credentials under an in-flight request. That
    same config must still declare the frozen capacity and tokenizer — drift is a
    configuration failure, never a silent re-measure against a smaller budget.
    """
    if target.config_id is not None:
        config_id = uuid.UUID(target.config_id)
        # One read, one decrypt, one snapshot: validating the row and decrypting
        # its key in separate reads could pair an old endpoint with a new key.
        try:
            config = await store.load_llm_call_config(user_id=owner_id, config_id=config_id)
        except store.ConfigNotFoundError as exc:
            raise ValueError("inspector_target_missing") from exc
        except store.LLMCredentialError as exc:
            raise ValueError("inspector_credential_unavailable") from exc
        review_input.recheck_target(
            target,
            model=config.model,
            base_url=config.base_url,
            params=config.params,
            has_user_config=True,
        )
        return {
            "OPENAI_API_KEY": config.api_key,
            "OPENAI_BASE_URL": config.base_url,
            "OPENAI_MODEL": config.model,
        }

    cfg = agent_config()
    # This initial evaluator supports the OpenAI-compatible endpoint only. Other
    # providers must supply an Inspector adapter, never silently reroute.
    if cfg.llm_provider not in {"openai", ""}:
        raise ValueError("unsupported_inspector_provider")
    env = {
        "OPENAI_API_KEY": cfg.openai_api_key,
        "OPENAI_BASE_URL": cfg.openai_base_url,
        "OPENAI_MODEL": cfg.openai_model,
    }
    if not all(env.get(key) for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")):
        raise ValueError("inspector_not_configured")
    review_input.recheck_target(
        target,
        model=env["OPENAI_MODEL"],
        base_url=env["OPENAI_BASE_URL"],
        params=None,
        has_user_config=False,
    )
    return env


async def model_inspection(owner_id: uuid.UUID, envelope: dict) -> Inspection:
    """One independent, tool-free evaluation; no private agent history is loaded.

    ``inspect_delivery`` binds the model/budget resolution to this call. A call
    made outside that path resolves and checks its own budget first, so neither
    route can send a request the budget never saw.
    """
    from frontier_agent.infra.config import get_config as agent_config

    target = review_input.current_target()
    if target is None:
        async with store.get_sessionmaker()() as session:
            target = await review_input.resolve_target(session, owner_id)
        review_input.check(envelope, target.capacity)

    env = await _bound_credentials(target, owner_id, agent_config)
    assert_local_endpoint(env["OPENAI_BASE_URL"], model=env["OPENAI_MODEL"])
    # Ark's DeepSeek V4 exposes a native thinking switch. Inspection is a bounded
    # classification, so reasoning tokens must not consume the whole completion
    # budget and leave an empty verdict (the failure seen in real-chain acceptance).
    host = (urlparse(env["OPENAI_BASE_URL"]).hostname or "").lower()
    extra_body = None
    if (host == "volces.com" or host.endswith(".volces.com")) and env[
        "OPENAI_MODEL"
    ].lower().startswith("deepseek-v4"):
        extra_body = {"thinking": {"type": "disabled"}}
    async with AsyncOpenAI(
        api_key=env["OPENAI_API_KEY"], base_url=env["OPENAI_BASE_URL"], timeout=75, max_retries=0
    ) as client:
        response = await client.chat.completions.create(
            # The model this request was budgeted for, never a re-resolved one.
            model=target.model,
            # The same reserve the input budget subtracts: a smaller completion cap
            # would leave unused headroom, a larger one would break the guarantee.
            max_completion_tokens=review_input.INSPECTOR_OUTPUT_RESERVE_TOKENS,
            extra_body=extra_body,
            # One construction rule, so the measured request is the sent request.
            messages=cast(
                "list[ChatCompletionMessageParam]", review_input.request_messages(envelope)
            ),
        )
    message = response.choices[0].message
    content = (message.content or "").strip()
    if not content:
        usage = response.usage
        details = getattr(usage, "completion_tokens_details", None)
        raise InspectorEmptyContent(
            finish_reason=response.choices[0].finish_reason,
            completion_tokens=getattr(usage, "completion_tokens", None),
            reasoning_tokens=getattr(details, "reasoning_tokens", None),
        )
    return Inspection.model_validate_json(content)


_CONVERGE_PAGE_SIZE = 50


async def _converge_finalization(run_id: uuid.UUID, session_id: uuid.UUID) -> None:
    async with store.get_sessionmaker().begin() as session:
        row = await session.get(sl.SuperLinkFinalization, run_id, with_for_update=True)
        if row is None or row.state != "executing" or row.worker_exited_at is not None:
            return
        verified = bool(row.process_identity) and await asyncio.to_thread(
            group_is_gone, row.process_identity
        )
        if not verified:
            if row.error_code == "worker_exit_unverified":
                return
            row.error_code = "worker_exit_unverified"
            await events.stage_for_session(
                session,
                session_id,
                type="sl.finalization.changed",
                change_key=f"finalization:{run_id}:converge:blocked",
                data={
                    "state": row.state,
                    "worker_exited": False,
                    "exit_code": row.exit_code,
                    "error_code": row.error_code,
                    "recovery_attempts": row.recovery_attempts,
                },
                invalidate=("runs", "deliveries", "actions"),
                source_kind="run",
                source_id=str(run_id),
                run_id=run_id,
            )
            await events.seal_changes(session)
            return
        row.state, row.error_code, row.retry_at = (
            "failed",
            "worker_exit_unobserved",
            None,
        )
        await events.stage_for_session(
            session,
            session_id,
            type="sl.finalization.changed",
            change_key=f"finalization:{run_id}:converge:failed",
            data={
                "state": row.state,
                "worker_exited": False,
                "exit_code": row.exit_code,
                "error_code": row.error_code,
                "recovery_attempts": row.recovery_attempts,
            },
            invalidate=("runs", "deliveries", "actions"),
            source_kind="run",
            source_id=str(run_id),
            run_id=run_id,
        )
        await events.seal_changes(session)


async def converge_orphan_finalizations() -> None:
    """Release a stranded FIFO only after the recorded worker group is gone.

    A missing exit witness is never treated as success: the finalization is
    failed, so registered deliveries stay unpublished. When the worker is still
    visible or its identity cannot be verified, the row stays executing and
    carries an actionable reason instead of blocking silently.

    Each pass sweeps every eligible row with a keyset cursor on ``run_id``. A
    blocked row therefore cannot occupy the window for later rows: the cursor
    moves past it and the next pass re-examines it, so convergence is reachable
    for every stranded finalization regardless of how many rows stay blocked.
    """
    after: uuid.UUID | None = None
    while True:
        statement = (
            select(
                sl.SuperLinkFinalization.run_id,
                store.Run.session_id,
            )
            .join(
                store.Run,
                store.Run.id == sl.SuperLinkFinalization.run_id,
            )
            .where(sl.SuperLinkFinalization.state == "executing")
            .where(sl.SuperLinkFinalization.worker_exited_at.is_(None))
            .where(store.Run.status.not_in(["queued", "running"]))
        )
        if after is not None:
            statement = statement.where(sl.SuperLinkFinalization.run_id > after)
        async with store.get_sessionmaker()() as session:
            rows = list(
                (
                    await session.execute(
                        statement.order_by(sl.SuperLinkFinalization.run_id).limit(
                            _CONVERGE_PAGE_SIZE
                        )
                    )
                ).all()
            )
        for run_id, session_id in rows:
            await _converge_finalization(run_id, session_id)
        if len(rows) < _CONVERGE_PAGE_SIZE:
            return
        after = rows[-1][0]


async def recover_finalizations(orch: Orchestrator) -> None:
    """Retry exited runs only. An orphan without an exit witness stays held."""
    async with store.get_sessionmaker()() as session:
        rows = list(
            (
                await session.execute(
                    select(sl.SuperLinkFinalization, store.Run)
                    .join(
                        store.Run,
                        store.Run.id == sl.SuperLinkFinalization.run_id,
                    )
                    .where(sl.SuperLinkFinalization.state == "pending")
                    .where(
                        sl.SuperLinkFinalization.recovery_attempts
                        < sl.SuperLinkFinalization.recovery_limit
                    )
                    .where(
                        sl.SuperLinkFinalization.retry_at.is_(None)
                        | (sl.SuperLinkFinalization.retry_at <= datetime.now(UTC))
                    )
                    .order_by(
                        sl.SuperLinkFinalization.attempted_at.asc().nulls_first(), store.Run.id
                    )
                    .limit(50)
                )
            ).all()
        )
    for finalization, run in rows:
        async with store.get_sessionmaker().begin() as session:
            claim = await session.get(sl.SuperLinkFinalization, run.id, with_for_update=True)
            now = datetime.now(UTC)
            if (
                claim is None
                or claim.state != "pending"
                or claim.recovery_attempts >= claim.recovery_limit
                or (claim.retry_at and claim.retry_at.replace(tzinfo=UTC) > now)
            ):
                continue
            claim.recovery_attempts += 1
            claim.retry_at = now + timedelta(seconds=30)
            await events.stage_for_session(
                session,
                run.session_id,
                type="sl.finalization.changed",
                change_key=f"finalization:{run.id}:retry:{claim.recovery_attempts}:claimed",
                data={
                    "state": claim.state,
                    "worker_exited": claim.worker_exited_at is not None,
                    "exit_code": claim.exit_code,
                    "error_code": claim.error_code,
                    "recovery_attempts": claim.recovery_attempts,
                },
                invalidate=("runs", "deliveries", "actions"),
                source_kind="run",
                source_id=str(run.id),
                run_id=run.id,
            )
            await events.seal_changes(session)
        try:
            async with asyncio.timeout(20):
                found = await asyncio.to_thread(artifacts.scan_outputs, run.id.hex)
                if found:
                    await store.record_artifacts(run_id=run.id, artifacts=found)
                from server.super_link.runtime import continuity_guard

                async with continuity_guard(run.id) as writable:
                    if writable:
                        await orch._ingest_conversation(
                            run.id.hex,
                            session_uuid=run.session_id,
                            pipeline_id=run.pipeline_id,
                            expected_head_run_id=finalization.expected_head_run_id,
                            enforce_expected_head=True,
                        )
                await finalize(run.id)
        except Exception:
            logger.warning("Super-link finalization retry deferred: %s", run.id)
        finally:
            async with store.get_sessionmaker().begin() as session:
                row = await session.get(sl.SuperLinkFinalization, run.id, with_for_update=True)
                if row is not None and row.state == "pending":
                    if not row.error_code:
                        row.error_code = "recovery_failed"
                    now = datetime.now(UTC)
                    row.attempted_at = now
                    row.retry_at = now + timedelta(seconds=30)
                    await events.stage_for_session(
                        session,
                        run.session_id,
                        type="sl.finalization.changed",
                        change_key=(
                            f"finalization:{run.id}:retry:{row.recovery_attempts}:deferred"
                        ),
                        data={
                            "state": row.state,
                            "worker_exited": row.worker_exited_at is not None,
                            "exit_code": row.exit_code,
                            "error_code": row.error_code,
                            "recovery_attempts": row.recovery_attempts,
                        },
                        invalidate=("runs", "deliveries", "actions"),
                        source_kind="run",
                        source_id=str(run.id),
                        run_id=run.id,
                    )
                    await events.seal_changes(session)


async def review_received() -> None:
    async with store.get_sessionmaker()() as session:
        candidates = list(
            (
                await session.execute(
                    select(sl.SuperLinkMessage.id, sl.SuperLinkSpace.user_id)
                    .join(
                        sl.SuperLinkReceipt,
                        sl.SuperLinkReceipt.message_id == sl.SuperLinkMessage.id,
                    )
                    .join(sl.SuperLinkSpace, sl.SuperLinkSpace.id == sl.SuperLinkMessage.space_id)
                    .outerjoin(
                        sl.SuperLinkReview, sl.SuperLinkReview.message_id == sl.SuperLinkMessage.id
                    )
                    .where(
                        sl.SuperLinkSpace.paused.is_(False),
                        sl.SuperLinkSpace.delivery_cutoff.is_(None)
                        | (sl.SuperLinkMessage.created_at > sl.SuperLinkSpace.delivery_cutoff),
                        sl.SuperLinkReview.message_id.is_(None)
                        | (sl.SuperLinkReview.lease_until <= datetime.now(UTC))
                        | (
                            (sl.SuperLinkReview.failure_kind == "technical")
                            & (sl.SuperLinkReview.verdict == "incomplete")
                            & (sl.SuperLinkReview.attempt_count < sl.SuperLinkReview.attempt_limit)
                            & sl.SuperLinkReview.lease_until.is_(None)
                            & (
                                sl.SuperLinkReview.retry_at.is_(None)
                                | (sl.SuperLinkReview.retry_at <= datetime.now(UTC))
                            )
                        ),
                    )
                    .order_by(sl.SuperLinkReceipt.received_at, sl.SuperLinkMessage.id)
                    .limit(5)
                )
            ).all()
        )

    async def review(message_id: uuid.UUID, owner_id: uuid.UUID) -> None:
        async def evaluate(envelope: dict, owner: uuid.UUID = owner_id) -> Inspection:
            return await model_inspection(owner, envelope)

        try:
            await inspect_delivery(message_id, evaluate, reviewer="independent-model-v1")
        except Exception:
            logger.warning("Super-link inspection deferred: %s", message_id)

    await asyncio.gather(*(review(mid, owner) for mid, owner in candidates))


async def admit_reviewed() -> None:
    async with store.get_sessionmaker()() as session:
        ids = list(
            await session.scalars(
                select(sl.SuperLinkMessage.id)
                .join(sl.SuperLinkSpace, sl.SuperLinkSpace.id == sl.SuperLinkMessage.space_id)
                .join(sl.SuperLinkReview, sl.SuperLinkReview.message_id == sl.SuperLinkMessage.id)
                .outerjoin(
                    sl.SuperLinkExecution,
                    sl.SuperLinkExecution.message_id == sl.SuperLinkMessage.id,
                )
                .where(
                    sl.SuperLinkSpace.delivery_cutoff.is_(None)
                    | (sl.SuperLinkMessage.created_at > sl.SuperLinkSpace.delivery_cutoff),
                    sl.SuperLinkReview.verdict.in_(["pass", "caveat"]),
                    sl.SuperLinkExecution.message_id.is_(None),
                    sl.SuperLinkReview.admission_held.is_(False),
                    sl.SuperLinkReview.admission_attempts < sl.SuperLinkReview.admission_limit,
                    sl.SuperLinkMessage.content_json["requests_execution"].as_boolean().is_(True),
                    sl.SuperLinkReview.admission_retry_at.is_(None)
                    | (sl.SuperLinkReview.admission_retry_at <= datetime.now(UTC)),
                )
                .order_by(
                    sl.SuperLinkReview.admission_attempted_at.asc().nulls_first(),
                    sl.SuperLinkReview.created_at,
                    sl.SuperLinkMessage.id,
                )
                .limit(50)
            )
        )
    for message_id in ids:
        error = None
        try:
            if await accept_delivery(message_id) is None:
                error = "admission_held"
        except Exception as exc:
            error = str(exc) if isinstance(exc, CollaborationError) else "admission_failed"
            logger.warning("Super-link execution admission deferred: %s", message_id)
        async with store.get_sessionmaker().begin() as session:
            row = await session.get(sl.SuperLinkReview, message_id, with_for_update=True)
            if row is not None:
                execution = await session.get(sl.SuperLinkExecution, message_id)
                if execution is not None:
                    error = None
                now = datetime.now(UTC)
                row.admission_attempted_at = now
                row.admission_error = error
                row.admission_retry_at = now + timedelta(seconds=30) if error else None
                if error and error not in {"queue_full", "admission_held"}:
                    if error == "admission_failed":
                        row.admission_attempts += 1
                    row.admission_held = (
                        error != "admission_failed" or row.admission_attempts >= row.admission_limit
                    )
                message = await session.get(sl.SuperLinkMessage, message_id)
                if message is not None:
                    await events.stage_for_space(
                        session,
                        message.space_id,
                        type="sl.admission.changed",
                        change_key=(
                            f"admission:{message_id}:{row.admission_attempts}:{error or 'accepted'}"
                        ),
                        data={
                            "message_id": str(message_id),
                            "run_id": str(execution.run_id) if execution is not None else None,
                            "attempts": row.admission_attempts,
                            "held": row.admission_held,
                            "error_code": error,
                        },
                        invalidate=("deliveries", "runs", "actions"),
                        source_kind="delivery",
                        source_id=str(message_id),
                        participant_id=message.recipient_id,
                        run_id=execution.run_id if execution is not None else None,
                    )
                    await events.seal_changes(session)


async def _chain_credit_waiting(session: AsyncSession, message: sl.SuperLinkMessage) -> bool:
    """Whether a human credit now covers this feedback's correction chain.

    ``accept_feedback`` reads the chain in its own transaction, so a grant can
    commit between its refusal and the row that records that refusal. Read here,
    under the space lock taken by the caller, the credit proves the refusal has
    already expired.
    """
    root = message.correction_root_id or message.id
    chain = await session.get(sl.SuperLinkCorrectionChain, (message.space_id, root))
    return chain is not None and chain.correction_credits > 0


async def dispatch_feedback() -> None:
    """Only this coordinator consumes inspection outcomes into correction Runs."""
    async with store.get_sessionmaker()() as session:
        ids = list(
            await session.scalars(
                select(sl.SuperLinkReview.message_id)
                .join(sl.SuperLinkMessage, sl.SuperLinkMessage.id == sl.SuperLinkReview.message_id)
                .join(sl.SuperLinkSpace, sl.SuperLinkSpace.id == sl.SuperLinkMessage.space_id)
                .outerjoin(
                    sl.SuperLinkFeedback,
                    sl.SuperLinkFeedback.message_id == sl.SuperLinkReview.message_id,
                )
                .where(
                    sl.SuperLinkSpace.delivery_cutoff.is_(None)
                    | (sl.SuperLinkMessage.created_at > sl.SuperLinkSpace.delivery_cutoff),
                    sl.SuperLinkReview.verdict.in_(["block", "incomplete"]),
                    sl.SuperLinkReview.failure_kind.in_(["business", "validation"]),
                    sl.SuperLinkReview.lease_until.is_(None),
                    sl.SuperLinkFeedback.run_id.is_(None),
                    sl.SuperLinkFeedback.message_id.is_(None)
                    | (
                        sl.SuperLinkFeedback.held.is_(False)
                        & (sl.SuperLinkFeedback.attempts < sl.SuperLinkFeedback.attempt_limit)
                        & (
                            sl.SuperLinkFeedback.retry_at.is_(None)
                            | (sl.SuperLinkFeedback.retry_at <= datetime.now(UTC))
                        )
                    ),
                )
                .order_by(
                    sl.SuperLinkFeedback.attempted_at.asc().nulls_first(),
                    sl.SuperLinkReview.created_at,
                    sl.SuperLinkReview.message_id,
                )
                .limit(50)
            )
        )
    for mid in ids:
        error = None
        accepted = False
        try:
            accepted = await accept_feedback(mid) is not None
            if not accepted:
                error = "feedback_held"
        except Exception as exc:
            error = str(exc) if isinstance(exc, CollaborationError) else "admission_failed"
        async with store.get_sessionmaker().begin() as session:
            message = await session.get(sl.SuperLinkMessage, mid)
            if message is None:
                continue
            await session.get(sl.SuperLinkSpace, message.space_id, with_for_update=True)
            row = await session.get(sl.SuperLinkFeedback, mid)
            review = await session.get(sl.SuperLinkReview, mid)
            if row is None and review is not None:
                row = sl.SuperLinkFeedback(
                    message_id=mid, review_number=review.attempt_count, attempts=0, attempt_limit=3
                )
                session.add(row)
            if row is None:
                continue
            if row.run_id:
                error = None
            now = datetime.now(UTC)
            row.attempted_at = now
            # The refusal was decided in an earlier transaction. A credit granted
            # since then makes it stale, and persisting ``held=True`` would retire
            # a feedback that credit was meant to wake: no later grant reopens an
            # already-blocked row. Other causes keep their hold untouched.
            if error == "correction_chain_halted" and await _chain_credit_waiting(session, message):
                error = None
                row.held = False
            row.error_code = error
            row.retry_at = now + timedelta(seconds=30) if error else None
            if error and error not in {"queue_full", "feedback_held"}:
                if error == "admission_failed":
                    row.attempts += 1
                row.held = error != "admission_failed" or row.attempts >= row.attempt_limit
            # The accepted run's success event is owned by accept_feedback; emitting
            # it here too would reuse the key with different data and fail the batch.
            if accepted:
                continue
            peer = await session.get(sl.SuperLinkParticipant, message.sender_id)
            await events.stage_for_space(
                session,
                message.space_id,
                type="sl.feedback.changed",
                change_key=f"feedback:{mid}:{row.attempts}:{error}",
                data={
                    "message_id": str(mid),
                    "review_number": row.review_number,
                    "run_id": str(row.run_id) if row.run_id else None,
                    "attempts": row.attempts,
                    "error_code": error,
                },
                invalidate=("deliveries", "runs", "actions"),
                source_kind="delivery",
                source_id=str(mid),
                participant_id=peer.id if peer else None,
                session_id=peer.session_id if peer else None,
                run_id=row.run_id,
            )
            await events.seal_changes(session)


async def _periodic(operation: Callable[[], Awaitable[object]]) -> None:
    """Independent lanes: a slow model cannot stall transport or completion recovery."""
    while True:
        cfg = get_config()
        if cfg.super_link_enabled and not cfg.restore_mode:
            try:
                await operation()
            except Exception:
                logger.warning("Super-link background operation deferred")
        await asyncio.sleep(2)


async def coordination_loop(orch: Orchestrator) -> None:
    from server.super_link.controls import reconcile_stops
    from server.super_link.gc import run_cleanup_lane

    cfg = get_config()
    async with Redis.from_url(
        cfg.super_link_redis_url, socket_timeout=5, socket_connect_timeout=5
    ) as redis:
        delivery = Delivery(redis, store.get_sessionmaker(), namespace=cfg.super_link_namespace)
        async with asyncio.TaskGroup() as tasks:
            for operation in (
                lambda: reconcile_stops(orch),
                converge_orphan_finalizations,
                settle_pending_handoffs,
                lambda: recover_finalizations(orch),
                delivery.relay,
                delivery.consume,
                review_received,
                admit_reviewed,
                dispatch_feedback,
                run_cleanup_lane,
            ):
                tasks.create_task(_periodic(operation))
