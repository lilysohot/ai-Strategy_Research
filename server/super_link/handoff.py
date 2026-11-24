"""Host side of the opt-in handoff contract: persisted obligation and receipt.

The workflow never parses prose into a completion. This module is the only place
that turns a committed registration, an explicit end/objection or a finished Run
into a business outcome, and it always writes that fact inside the caller's
transaction so an event can never outlive a rollback.

Lock order is the existing one: space row, then finalization row, then the
handoff row. No function here holds a lock across a model or network call.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal, cast

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from server import store
from server.super_link import events
from server.super_link import models as sl
from server.super_link.contracts import CollaborationError

CONTRACT_VERSION = 1
PAGE_SIZE = 50

RESOLVED = frozenset({"not_required", "registered", "ended", "objection_recorded"})
RECOVERABLE = frozenset({"missing", "registration_failed"})
TASK_KINDS = frozenset({"initial", "execution", "feedback", "recovery", "direct"})
RELATIONS = frozenset({"delivery", "reply", "revision", "none"})
DECISIONS = frozenset({"ended", "objection_recorded"})
DECISION_FIELDS = {
    "kind",
    "decision_key",
    "expected_version",
    "reason",
    "completed",
    "unresolved",
    "evidence_refs",
}

# Only the matching message satisfies an obligation; other lawful messages in the
# same Run still register normally (spec §3.4).
_TERMINAL_CONFLICT = "handoff_terminal_conflict"


@dataclass(frozen=True)
class HandoffSeed:
    """Caller-supplied, host-owned obligation. The model never edits these values."""

    task_kind: Literal["initial", "execution", "feedback", "recovery", "direct"]
    obligation: Literal["none", "resolve_handoff"]
    expected_relation: Literal["delivery", "reply", "revision", "none"]
    recipient_id: uuid.UUID | None = None
    request_id: uuid.UUID | None = None
    source_message_id: uuid.UUID | None = None
    review_number: int | None = None
    parent_run_id: uuid.UUID | None = None

    @property
    def recovery_index(self) -> int:
        return 1 if self.task_kind == "recovery" else 0


def initial_seed(recipient_id: uuid.UUID) -> HandoffSeed:
    """The first Team research Run must hand its result over formally."""
    return HandoffSeed("initial", "resolve_handoff", "delivery", recipient_id=recipient_id)


def execution_seed(message: sl.SuperLinkMessage) -> HandoffSeed:
    """A review-admitted execution request is answered once, to its sender."""
    return HandoffSeed(
        "execution",
        "resolve_handoff",
        "reply",
        recipient_id=message.sender_id,
        request_id=message.request_id,
        source_message_id=message.id,
    )


def feedback_seed(message: sl.SuperLinkMessage, review_number: int) -> HandoffSeed:
    """A correction Run must either revise the named delivery or decide explicitly."""
    return HandoffSeed(
        "feedback",
        "resolve_handoff",
        "revision",
        recipient_id=message.recipient_id,
        request_id=message.request_id,
        source_message_id=message.id,
        review_number=review_number,
    )


def direct_seed() -> HandoffSeed:
    """Human continuations carry no automatic handoff obligation."""
    return HandoffSeed("direct", "none", "none")


def recovery_seed(origin: sl.SuperLinkHandoff) -> HandoffSeed:
    """Copy the original goal/relation into a new identity; never inherit success."""
    relation = origin.expected_relation
    if relation not in RELATIONS or relation == "none":
        raise CollaborationError("invalid_handoff_seed")
    return HandoffSeed(
        "recovery",
        "resolve_handoff",
        cast(Literal["delivery", "reply", "revision"], relation),
        recipient_id=origin.recipient_id,
        request_id=origin.request_id,
        source_message_id=origin.source_message_id,
        review_number=origin.review_number,
        parent_run_id=origin.run_id,
    )


def _validate(seed: HandoffSeed) -> None:
    if seed.task_kind not in TASK_KINDS or seed.expected_relation not in RELATIONS:
        raise CollaborationError("invalid_handoff_seed")
    if seed.task_kind == "direct":
        if seed.obligation != "none" or seed.expected_relation != "none":
            raise CollaborationError("invalid_handoff_seed")
        return
    if seed.obligation != "resolve_handoff" or seed.recipient_id is None:
        raise CollaborationError("invalid_handoff_seed")
    if seed.expected_relation == "delivery" and (
        seed.source_message_id is not None or seed.task_kind not in {"initial", "recovery"}
    ):
        raise CollaborationError("invalid_handoff_seed")
    if seed.expected_relation in {"reply", "revision"} and seed.source_message_id is None:
        raise CollaborationError("invalid_handoff_seed")
    if seed.task_kind == "feedback" and (
        seed.expected_relation != "revision" or seed.review_number is None
    ):
        raise CollaborationError("invalid_handoff_seed")
    if (seed.task_kind == "recovery") != (seed.parent_run_id is not None):
        raise CollaborationError("invalid_handoff_seed")


async def create(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    space_id: uuid.UUID,
    participant_id: uuid.UUID,
    goal_version: int,
    seed: HandoffSeed,
    root_run_id: uuid.UUID | None = None,
) -> sl.SuperLinkHandoff:
    """Create the obligation in the same transaction as its Run and dispatch row."""
    _validate(seed)
    existing = await session.get(sl.SuperLinkHandoff, run_id)
    if existing is not None:
        return existing
    row = sl.SuperLinkHandoff(
        run_id=run_id,
        space_id=space_id,
        participant_id=participant_id,
        recipient_id=seed.recipient_id,
        contract_version=CONTRACT_VERSION,
        goal_version=goal_version,
        task_kind=seed.task_kind,
        obligation=seed.obligation,
        expected_relation=seed.expected_relation,
        request_id=seed.request_id,
        source_message_id=seed.source_message_id,
        review_number=seed.review_number,
        root_run_id=root_run_id or run_id,
        parent_run_id=seed.parent_run_id,
        recovery_index=seed.recovery_index,
        recovery_limit=1,
        outcome="not_required" if seed.obligation == "none" else "pending",
        outcome_version=1,
    )
    session.add(row)
    await session.flush()
    await stage(session, row)
    return row


async def for_run(session: AsyncSession, run_id: uuid.UUID) -> sl.SuperLinkHandoff | None:
    return await session.get(sl.SuperLinkHandoff, run_id)


async def _role(session: AsyncSession, participant_id: uuid.UUID) -> str:
    participant = await session.get(sl.SuperLinkParticipant, participant_id)
    if participant is None:
        raise CollaborationError("handoff_binding_missing")
    return participant.role


async def _authorize(
    session: AsyncSession,
    row: sl.SuperLinkHandoff,
    *,
    lock: bool = False,
) -> tuple[sl.SuperLinkSpace, store.Run]:
    """Owner, live research session and Run/member binding, for reads and writes.

    A revoked owner, a soft-deleted participant session or a Run bound to another
    session must not read the contract and must not certify an outcome. Callers
    that write pass ``lock=True`` so the space and Run rows are held in the same
    transaction; a refused call therefore writes no state and stages no event.
    """
    if lock:
        space = await session.get(sl.SuperLinkSpace, row.space_id, with_for_update=True)
        run = await session.get(store.Run, row.run_id, with_for_update=True)
        # The initial lookup can precede a competing transaction's commit.
        # Refresh under the established space -> Run -> handoff lock order;
        # the identity map must not certify a decision from a stale outcome.
        await session.refresh(row, with_for_update=True)
    else:
        space = await session.get(sl.SuperLinkSpace, row.space_id)
        run = await session.get(store.Run, row.run_id)
    member = await session.get(sl.SuperLinkParticipant, row.participant_id)
    owner = await session.get(store.User, space.user_id) if space is not None else None
    research = await session.get(store.Session, run.session_id) if run is not None else None
    if (
        space is None
        or run is None
        or member is None
        or owner is None
        or research is None
        or owner.status != "active"
        or research.deleted_at is not None
        or member.space_id != row.space_id
        or member.session_id != run.session_id
    ):
        raise CollaborationError("handoff_not_authorized")
    return space, run


def contract_of(row: sl.SuperLinkHandoff, role: str) -> dict[str, Any]:
    return {
        "contract_version": row.contract_version,
        "run_id": str(row.run_id),
        "space_id": str(row.space_id),
        "participant_id": str(row.participant_id),
        "role": role,
        "goal_version": row.goal_version,
        "task_kind": row.task_kind,
        "obligation": row.obligation,
        "recipient_id": str(row.recipient_id) if row.recipient_id else None,
        "request_id": str(row.request_id) if row.request_id else None,
        "source_message_id": str(row.source_message_id) if row.source_message_id else None,
        "review_number": row.review_number,
        "expected_relation": row.expected_relation,
        "root_run_id": str(row.root_run_id),
        "parent_run_id": str(row.parent_run_id) if row.parent_run_id else None,
        "recovery_index": row.recovery_index,
        "recovery_limit": row.recovery_limit,
    }


async def _receipt(
    session: AsyncSession, row: sl.SuperLinkHandoff
) -> dict[str, Any] | None:
    if row.outcome != "registered" or row.message_id is None:
        return None
    message = await session.get(sl.SuperLinkMessage, row.message_id)
    if message is None or message.space_id != row.space_id:
        # A persisted outcome without its delivery is corruption, never success.
        raise CollaborationError("handoff_receipt_missing")
    return {
        "message_id": str(message.id),
        "source_run_id": str(message.source_run_id),
        "space_id": str(message.space_id),
        "sender_id": str(message.sender_id),
        "recipient_id": str(message.recipient_id),
        "goal_version": message.goal_version,
        "request_id": str(message.request_id),
        "in_reply_to": str(message.in_reply_to) if message.in_reply_to else None,
        "revises_message_id": (
            str(message.revises_message_id) if message.revises_message_id else None
        ),
    }


async def status_of(session: AsyncSession, row: sl.SuperLinkHandoff) -> dict[str, Any]:
    decision = row.decision_json or {}
    return {
        "outcome": row.outcome,
        "outcome_version": row.outcome_version,
        "receipt": await _receipt(session, row),
        "decision_key": str(row.decision_key) if row.decision_key else None,
        "reason": str(decision.get("reason") or "") if decision else "",
        "error_code": row.error_code,
    }


async def snapshot(session: AsyncSession, run_id: uuid.UUID) -> dict[str, Any]:
    """Authenticated host answer for ``handoff_contract``/``handoff_status``.

    Reads use the same authorization as writes: a revoked owner or a deleted
    research session closes the socket's answer, not only its ability to write.
    """
    row = await for_run(session, run_id)
    if row is None:
        raise CollaborationError("contract_missing")
    if row.contract_version != CONTRACT_VERSION:
        raise CollaborationError("unknown_contract_version")
    await _authorize(session, row)
    return {
        "ok": True,
        "contract": contract_of(row, await _role(session, row.participant_id)),
        "status": await status_of(session, row),
    }


async def stage(session: AsyncSession, row: sl.SuperLinkHandoff) -> None:
    await events.stage_for_space(
        session,
        row.space_id,
        type="sl.handoff.changed",
        change_key=f"handoff:{row.run_id}:{row.outcome_version}",
        data={
            "outcome": row.outcome,
            "outcome_version": row.outcome_version,
            "task_kind": row.task_kind,
            "obligation": row.obligation,
            "expected_relation": row.expected_relation,
            "message_id": str(row.message_id) if row.message_id else None,
            "source_message_id": str(row.source_message_id) if row.source_message_id else None,
            "review_number": row.review_number,
            "recovery_index": row.recovery_index,
            "error_code": row.error_code,
        },
        invalidate=("space", "runs", "deliveries", "actions"),
        source_kind="run",
        source_id=str(row.run_id),
        participant_id=row.participant_id,
        run_id=row.run_id,
    )


def _matches(row: sl.SuperLinkHandoff, message: sl.SuperLinkMessage) -> bool:
    if row.obligation != "resolve_handoff":
        return False
    # A message committed after the goal moved on is lawful, but it answers the
    # new goal: it can never satisfy the obligation frozen at another version.
    if message.goal_version != row.goal_version:
        return False
    if row.recipient_id is not None and message.recipient_id != row.recipient_id:
        return False
    if row.request_id is not None and message.request_id != row.request_id:
        return False
    if row.expected_relation == "delivery":
        return message.in_reply_to is None and message.revises_message_id is None
    if row.expected_relation == "revision":
        return message.revises_message_id == row.source_message_id
    if row.expected_relation == "reply":
        return (
            message.in_reply_to == row.source_message_id
            and message.revises_message_id is None
        )
    return False


async def record_registration(
    session: AsyncSession, *, run_id: uuid.UUID, message: sl.SuperLinkMessage
) -> None:
    """Match a committed message to the obligation; other messages stay neutral.

    The row lock makes concurrent registrations in one Run serial, so a retry
    cannot double-increment the version or swap the receipt.
    """
    row = await session.get(sl.SuperLinkHandoff, run_id, with_for_update=True)
    if row is None or row.space_id != message.space_id or not _matches(row, message):
        return
    if row.outcome in {"ended", "objection_recorded"}:
        raise CollaborationError(_TERMINAL_CONFLICT)
    if row.outcome == "registered":
        return
    # Certifying an obligation is a write: a revoked owner or a deleted session
    # must not be able to turn a lawful message into business completion.
    await _authorize(session, row, lock=True)
    row.outcome, row.message_id = "registered", message.id
    row.error_code = None
    row.outcome_version += 1
    await stage(session, row)


async def record_decision(
    session: AsyncSession, *, run_id: uuid.UUID, payload: dict[str, Any]
) -> None:
    """Persist an explicit end/objection, idempotent by key and normalised content."""
    if set(payload) - DECISION_FIELDS:
        raise CollaborationError("unknown_decision_field")
    kind = payload.get("kind")
    if kind not in DECISIONS:
        raise CollaborationError("invalid_handoff_decision")
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise CollaborationError("invalid_handoff_decision")
    raw_version = payload.get("expected_version")
    try:
        decision_key = uuid.UUID(str(payload.get("decision_key")))
        expected = int(raw_version) if raw_version is not None else 0
    except (TypeError, ValueError):
        raise CollaborationError("invalid_handoff_decision") from None
    if expected < 1:
        raise CollaborationError("invalid_handoff_decision")
    decision = {
        "kind": kind,
        "reason": reason,
        "completed": str(payload.get("completed") or "")[:4000],
        "unresolved": str(payload.get("unresolved") or "")[:4000],
        "evidence_refs": [str(item)[:500] for item in (payload.get("evidence_refs") or [])][
            :20
        ],
    }
    row = await for_run(session, run_id)
    if row is None or row.obligation != "resolve_handoff":
        raise CollaborationError("handoff_contract_required")
    # Re-authorize inside the write transaction (owner, live session, Run/member
    # binding) so a refused call writes no state and stages no event.
    space, run = await _authorize(session, row, lock=True)
    finalization = await session.get(sl.SuperLinkFinalization, run_id)
    if (
        space.control_state in {"stopping", "stopped"}
        or finalization is None
        or finalization.state != "executing"
        or finalization.worker_exited_at is not None
        or run.status not in {"queued", "running"}
    ):
        raise CollaborationError("decision_closed")
    if row.outcome == "registered":
        raise CollaborationError(_TERMINAL_CONFLICT)
    if row.outcome in DECISIONS:
        if row.decision_key == decision_key and (row.decision_json or {}) == decision:
            return
        raise CollaborationError("decision_key_conflict")
    if expected != row.outcome_version:
        raise CollaborationError("stale_handoff_version")
    row.outcome, row.decision_key, row.decision_json = kind, decision_key, decision
    row.error_code = None
    row.outcome_version += 1
    await stage(session, row)


def _missing_code(
    run: store.Run, finalization: sl.SuperLinkFinalization | None
) -> str:
    # A Run stopped before launch never created finalization rows; it cannot
    # have delivered anything either, so the obligation is explicitly missing.
    if finalization is None:
        return "handoff_run_not_complete"
    if (
        run.status != "completed"
        or run.error
        or finalization.exit_code not in {0, None}
        or finalization.state == "failed"
    ):
        return "handoff_run_not_complete"
    return "handoff_not_registered"


async def settle_exit(
    session: AsyncSession,
    *,
    run: store.Run,
    finalization: sl.SuperLinkFinalization | None,
) -> bool:
    """Turn an unfinished obligation into ``missing`` once the Run cannot deliver.

    Idempotent: a terminal or already-missing outcome produces no new event.
    Never overwrites a committed registration, an explicit decision or a
    registration failure the host may still retry.
    """
    row = await for_run(session, run.id)
    if row is None or row.obligation != "resolve_handoff":
        return False
    if row.outcome != "pending":
        return False
    code = _missing_code(run, finalization)
    row.outcome, row.error_code = "missing", code
    row.outcome_version += 1
    await stage(session, row)
    return True


async def settle_pending() -> int:
    """Bounded keyset sweep for Runs that ended outside the finalize path.

    A blocked page never starves later rows: the cursor advances by ``run_id``
    and the next pass re-examines whatever stayed unresolved.
    """
    settled = 0
    after: uuid.UUID | None = None
    while True:
        statement = (
            select(sl.SuperLinkHandoff.run_id)
            .join(store.Run, store.Run.id == sl.SuperLinkHandoff.run_id)
            # Outer join: a Run stopped before launch has no finalization row and
            # would otherwise stay ``pending`` forever.
            .outerjoin(
                sl.SuperLinkFinalization,
                sl.SuperLinkFinalization.run_id == sl.SuperLinkHandoff.run_id,
            )
            .where(
                sl.SuperLinkHandoff.obligation == "resolve_handoff",
                sl.SuperLinkHandoff.outcome == "pending",
                store.Run.status.not_in(["queued", "running"]),
                or_(
                    sl.SuperLinkFinalization.state.in_(["ready", "failed"]),
                    sl.SuperLinkFinalization.run_id.is_(None),
                ),
            )
        )
        if after is not None:
            statement = statement.where(sl.SuperLinkHandoff.run_id > after)
        async with store.get_sessionmaker()() as session:
            rows = list(
                await session.scalars(
                    statement.order_by(sl.SuperLinkHandoff.run_id).limit(PAGE_SIZE)
                )
            )
        for run_id in rows:
            async with store.get_sessionmaker().begin() as session:
                finalization = await session.get(
                    sl.SuperLinkFinalization, run_id, with_for_update=True
                )
                row = await session.get(sl.SuperLinkHandoff, run_id, with_for_update=True)
                run = await session.get(store.Run, run_id)
                if row is None or run is None:
                    continue
                if await settle_exit(session, run=run, finalization=finalization):
                    settled += 1
                    await events.seal_changes(session)
        if len(rows) < PAGE_SIZE:
            return settled
        after = rows[-1]


def projection(row: sl.SuperLinkHandoff, *, space: sl.SuperLinkSpace | None) -> dict:
    """Read-only, redacted view for management projections; never model prose."""
    return {
        "contract_version": row.contract_version,
        "task_kind": row.task_kind,
        "obligation": row.obligation,
        "outcome": row.outcome,
        "outcome_version": row.outcome_version,
        "expected_relation": row.expected_relation,
        "message_id": str(row.message_id) if row.message_id else None,
        "source_message_id": str(row.source_message_id) if row.source_message_id else None,
        "review_number": row.review_number,
        "root_run_id": str(row.root_run_id),
        "parent_run_id": str(row.parent_run_id) if row.parent_run_id else None,
        "recovery_index": row.recovery_index,
        "recovery_limit": row.recovery_limit,
        "error_code": row.error_code,
        "recoverable": (
            row.obligation == "resolve_handoff"
            and row.outcome in RECOVERABLE
            and row.recovery_index < row.recovery_limit
            and space is not None
            and not space.paused
            and space.control_state == "active"
        ),
    }


async def contract_from_worker(run_id: uuid.UUID, payload: dict[str, Any]) -> dict[str, Any]:
    """Channel RPC: the Run identity comes from the authenticated bridge."""
    if payload:
        raise CollaborationError("unknown_handoff_field")
    async with store.get_sessionmaker()() as session:
        return await snapshot(session, run_id)


async def status_from_worker(run_id: uuid.UUID, payload: dict[str, Any]) -> dict[str, Any]:
    """Channel RPC: read back the committed outcome after a lost response."""
    return await contract_from_worker(run_id, payload)


async def resolve_from_worker(run_id: uuid.UUID, payload: dict[str, Any]) -> dict[str, Any]:
    """Channel RPC: persist an explicit decision and return the committed status."""
    async with store.get_sessionmaker().begin() as session:
        await record_decision(session, run_id=run_id, payload=payload)
        await events.seal_changes(session)
        return await snapshot(session, run_id)


LEGACY_PROJECTION = {
    "contract_version": None,
    "task_kind": None,
    "obligation": None,
    "outcome": "legacy_unknown",
    "outcome_version": None,
    "expected_relation": None,
    "message_id": None,
    "source_message_id": None,
    "review_number": None,
    "root_run_id": None,
    "parent_run_id": None,
    "recovery_index": None,
    "recovery_limit": None,
    "error_code": None,
    "recoverable": False,
}


__all__ = [
    "CONTRACT_VERSION",
    "DECISIONS",
    "LEGACY_PROJECTION",
    "RECOVERABLE",
    "RESOLVED",
    "HandoffSeed",
    "contract_from_worker",
    "contract_of",
    "create",
    "direct_seed",
    "execution_seed",
    "feedback_seed",
    "for_run",
    "initial_seed",
    "projection",
    "record_decision",
    "record_registration",
    "recovery_seed",
    "resolve_from_worker",
    "settle_exit",
    "settle_pending",
    "snapshot",
    "stage",
    "status_from_worker",
    "status_of",
]
