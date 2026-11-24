"""Opt-in completion contract. The host port, never model prose, owns receipts.

This module has no server/database imports. A controller belongs to exactly one
main execution scope; planning, members and reporter loops cannot inherit it.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from typing import Any, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from frontier_agent.core.execution_context import get_current_execution_scope
from frontier_agent.core.loop_types import (
    WALL_DEADLINE_MONOTONIC_KEY,
    AgentLoopResult,
    BaseObserver,
    Intervention,
    ToolCallIntervention,
    TurnContext,
    wall_deadline_remaining_s,
)

HANDOFF_KEY = "execution_handoff"
HANDOFF_DEADLINE_KEY = "handoff_deadline_monotonic"
HANDOFF_TOOLS = (
    "register_super_link_delivery",
    "resolve_super_link_handoff",
    "read_super_link_inbox",
    # Only bound for Runs whose host advertised the v3 evidence contract; listing
    # it here just keeps preparation available inside the handoff window.
    "prepare_super_link_evidence",
    "read_file",
)
RESOLVED = frozenset({"not_required", "registered", "ended", "objection_recorded"})
#: Preparation refusals that make "prepare again" pointless. Budget and pause are
#: termination conditions, not invitations to retry with a different selection.
PREPARE_BLOCKING_ERRORS = frozenset({"prepare_budget_exhausted", "space_paused"})


class HandoffContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    contract_version: Literal[1]
    run_id: UUID
    space_id: UUID
    participant_id: UUID
    role: Literal["team", "single"]
    goal_version: int = Field(ge=1)
    task_kind: Literal["initial", "execution", "feedback", "recovery", "direct"]
    obligation: Literal["none", "resolve_handoff"]
    recipient_id: UUID | None = None
    request_id: UUID | None = None
    source_message_id: UUID | None = None
    review_number: int | None = Field(default=None, ge=1)
    expected_relation: Literal["delivery", "reply", "revision", "none"]
    root_run_id: UUID
    parent_run_id: UUID | None = None
    recovery_index: int = Field(default=0, ge=0, le=1)
    recovery_limit: Literal[1] = 1

    @model_validator(mode="before")
    @classmethod
    def version_type(cls, value: Any) -> Any:
        if isinstance(value, dict) and type(value.get("contract_version")) is not int:
            raise ValueError("invalid_contract_version")
        return value

    @model_validator(mode="after")
    def coherent(self) -> HandoffContract:
        if self.task_kind == "direct":
            if self.obligation != "none":
                raise ValueError("invalid_direct_handoff")
        elif self.obligation != "resolve_handoff":
            raise ValueError("handoff_obligation_required")
        if self.task_kind == "initial" and self.expected_relation != "delivery":
            raise ValueError("invalid_initial_handoff")
        if self.task_kind == "execution" and self.expected_relation != "reply":
            raise ValueError("invalid_reply_handoff")
        if (self.task_kind == "recovery") != (self.recovery_index == 1):
            raise ValueError("invalid_handoff_recovery")
        if self.obligation == "none":
            if self.expected_relation != "none":
                raise ValueError("invalid_handoff_relation")
        elif self.recipient_id is None or self.expected_relation == "none":
            raise ValueError("handoff_recipient_required")
        if self.expected_relation in {"revision", "reply"} and (
            self.source_message_id is None or self.request_id is None
        ):
            raise ValueError("handoff_source_required")
        if self.task_kind == "feedback" and (
            self.expected_relation != "revision" or self.review_number is None
        ):
            raise ValueError("handoff_review_required")
        if self.recovery_index == 0:
            if self.root_run_id != self.run_id or self.parent_run_id is not None:
                raise ValueError("invalid_handoff_root")
        elif self.parent_run_id is None or self.root_run_id == self.run_id:
            raise ValueError("invalid_handoff_parent")
        return self


class RegistrationReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    message_id: UUID
    source_run_id: UUID
    space_id: UUID
    sender_id: UUID
    recipient_id: UUID
    goal_version: int
    request_id: UUID
    in_reply_to: UUID | None = None
    revises_message_id: UUID | None = None


class HandoffStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: Literal[
        "not_required",
        "pending",
        "registered",
        "ended",
        "objection_recorded",
        "missing",
        "registration_failed",
    ]
    outcome_version: int = Field(ge=1)
    receipt: RegistrationReceipt | None = None
    decision_key: UUID | None = None
    reason: str = ""
    error_code: str | None = None


class HandoffPort(Protocol):
    async def snapshot(self) -> Mapping[str, Any]:
        """Return {ok, contract, status} from the authenticated host channel."""
        ...


class HandoffController:
    """Bounded finishing state and validated host snapshots for one Run."""

    def __init__(
        self, contract: HandoffContract, port: HandoffPort, *, evidence_version: int = 0
    ) -> None:
        self.contract = contract
        self.port = port
        self.status = HandoffStatus(
            outcome="not_required" if contract.obligation == "none" else "pending",
            outcome_version=1,
        )
        self.error: str | None = None
        self.task_id: str | None = None
        self.role_id = "agent_team_main" if contract.role == "team" else "stateful_react"
        #: The version frozen when this Run was dispatched. It decides whether the
        #: completion condition mentions preparation at all, never the live setting.
        self.evidence_version = max(0, int(evidence_version or 0))
        self.requested = False
        self.attempts = 0
        self.exhausted = False
        #: Set when the host refused preparation for budget/pause. The window then
        #: stops offering the tool, so a plan cannot loop on a dead operation.
        self.prepare_blocked: str | None = None
        self.deadline: float | None = None
        self._poll_turn: int | None = None
        self._offer_turn: int | None = None
        self._saved_deadline: Any = None
        self._installed_deadline: float | None = None

    def bind(self, task_id: str, run_id: str | None, role_id: str) -> None:
        try:
            bound = self.contract.run_id if not run_id else UUID(run_id)
        except ValueError:
            raise ValueError("contract_binding_mismatch") from None
        if bound != self.contract.run_id or role_id != self.role_id:
            raise ValueError("contract_binding_mismatch")
        if self.task_id is not None and self.task_id != task_id:
            raise ValueError("handoff_scope_reuse")
        self.task_id = task_id

    @property
    def required(self) -> bool:
        return self.contract.obligation == "resolve_handoff"

    @property
    def resolved(self) -> bool:
        return self.status.outcome in RESOLVED and self.error is None

    def accept(self, payload: Mapping[str, Any]) -> None:
        """Only callers of the trusted port use this; never an on_tool_result parser."""
        if payload.get("ok") is not True:
            raise ValueError("handoff_status_unconfirmed")
        if HandoffContract.model_validate(payload.get("contract")) != self.contract:
            raise ValueError("contract_binding_mismatch")
        status = HandoffStatus.model_validate(payload.get("status"))
        if (status.outcome == "not_required") != (not self.required):
            raise ValueError("handoff_obligation_mismatch")
        if status.outcome == "registered":
            receipt = status.receipt
            c = self.contract
            if receipt is None or (
                receipt.source_run_id,
                receipt.space_id,
                receipt.sender_id,
                receipt.recipient_id,
                receipt.goal_version,
            ) != (c.run_id, c.space_id, c.participant_id, c.recipient_id, c.goal_version):
                raise ValueError("handoff_receipt_mismatch")
            if c.request_id is not None and receipt.request_id != c.request_id:
                raise ValueError("handoff_request_mismatch")
            if c.expected_relation == "revision" and (
                receipt.revises_message_id != c.source_message_id
            ):
                # A revision inherits the original's reply target; the revision
                # link is the identity that satisfies this obligation.
                raise ValueError("handoff_revision_mismatch")
            if c.expected_relation == "reply" and (
                receipt.in_reply_to != c.source_message_id or receipt.revises_message_id is not None
            ):
                raise ValueError("handoff_reply_mismatch")
            if c.expected_relation == "delivery" and (
                receipt.in_reply_to is not None or receipt.revises_message_id is not None
            ):
                raise ValueError("handoff_relation_mismatch")
            if (
                c.expected_relation == "delivery"
                and c.request_id is None
                and (receipt.request_id != receipt.message_id)
            ):
                raise ValueError("handoff_request_mismatch")
        elif status.receipt is not None:
            raise ValueError("handoff_conflicting_outcomes")
        if (
            status.outcome not in {"ended", "objection_recorded"}
            and status.decision_key is not None
        ):
            raise ValueError("handoff_conflicting_outcomes")
        if status.outcome in {"ended", "objection_recorded"} and (
            status.decision_key is None or not status.reason.strip()
        ):
            raise ValueError("handoff_decision_unconfirmed")
        if status.outcome_version < self.status.outcome_version or (
            status.outcome_version == self.status.outcome_version and status != self.status
        ):
            raise ValueError("stale_handoff_status")
        if self.status.outcome in RESOLVED and status != self.status:
            raise ValueError("handoff_terminal_conflict")
        self.status, self.error = status, None

    async def refresh(self) -> None:
        if self.resolved:
            # A committed registration/decision is immutable. Later publication,
            # goal changes and review remain host concerns, not a receipt downgrade.
            return
        timeout = 20.0
        if self.deadline is not None:
            timeout = min(timeout, self.deadline - time.monotonic())
        if timeout <= 0:
            return
        try:
            async with asyncio.timeout(timeout):
                self.accept(await self.port.snapshot())
        except (TimeoutError, OSError):
            self.error = "handoff_status_unconfirmed"
        except ValueError:
            self.error = "handoff_contract_or_receipt_invalid"
        except Exception:
            # A port/transport failure must not escape into best-effort observer
            # error handling and accidentally turn a missing receipt into success.
            self.error = "handoff_status_unconfirmed"

    def can_retry(self, ctx: TurnContext) -> bool:
        return (
            not self.exhausted
            and self.attempts < 2
            and ctx.turn < ctx.max_turns - 1
            and (self.deadline is None or time.monotonic() < self.deadline)
        )

    def restore_deadline(self) -> None:
        scope = get_current_execution_scope()
        if scope and self._installed_deadline is not None:
            if scope.metadata.get(WALL_DEADLINE_MONOTONIC_KEY) == self._installed_deadline:
                if self._saved_deadline is None:
                    scope.metadata.pop(WALL_DEADLINE_MONOTONIC_KEY, None)
                else:
                    scope.metadata[WALL_DEADLINE_MONOTONIC_KEY] = self._saved_deadline
            self._installed_deadline = None

    def offer(self, ctx: TurnContext) -> Intervention | None:
        if self.resolved or not self.required:
            return None
        self.requested = True
        if self._offer_turn != ctx.turn:
            if not self.can_retry(ctx):
                self.exhausted = True
                return None
            self.attempts += 1
            self._offer_turn = ctx.turn
        scope = get_current_execution_scope()
        if scope and self.deadline is not None:
            old = scope.metadata.get(WALL_DEADLINE_MONOTONIC_KEY)
            self._saved_deadline = old
            self._installed_deadline = (
                min(old, self.deadline) if isinstance(old, (int, float)) else self.deadline
            )
            scope.metadata[WALL_DEADLINE_MONOTONIC_KEY] = self._installed_deadline
            scope.metadata[HANDOFF_DEADLINE_KEY] = self.deadline
        return Intervention(
            inject_messages=[
                "[formal handoff pending] Research prose is not a delivery receipt. "
                "Register the handoff using the fixed recipient/source below, or call "
                "resolve_super_link_handoff with an explicit end/objection and its limits. "
                "Do not repeat business side effects. Registration is not publication or approval. "
                + self.contract.model_dump_json()
                + " Current host outcome/version: "
                + self.status.model_dump_json()
                + self._completion_note()
            ],
            allowed_tool_names=self._available_tools(),
        )

    def stopped_guidance(self) -> str:
        """What to do once the host refuses further preparation.

        One source for both surfaces — the window note and the refusal returned
        when the model retries the tool. A refusal for budget or pause says
        nothing about whether the answer states external facts, so it must never
        read as permission to switch declaration.
        """
        return (
            "If a package you already prepared is still valid, register with it. Otherwise "
            "close the handoff with resolve_super_link_handoff and record ended/objection. A "
            "budget or pause refusal says nothing about whether the answer states external "
            "facts: do not switch to declaration=no_material_facts to escape the requirement, "
            "and do not rewrite the body to fit a declaration."
        )

    def _completion_note(self) -> str:
        """What "done" means for this Run. Empty unless the Run advertised v3.

        A legacy or plain Run must keep byte-identical instructions, so the note
        is gated on the frozen version rather than on the live configuration.
        """
        if self.prepare_blocked:
            return (
                "\n[evidence preparation stopped] The host refused further preparation ("
                + self.prepare_blocked
                + "). Do not retry it. "
                + self.stopped_guidance()
                + " If the host cannot be reached, the bounded attempt limit ends this window "
                "with the delivery left unconfirmed."
            )
        if self.evidence_version < 3:
            return ""
        return (
            "\nCompletion condition for this Run: select the necessary materials, call "
            "prepare_super_link_evidence, then register with register_super_link_delivery. "
            "A successful preparation is not a completed delivery. Keep the plan you already "
            "have; no extra sub-agent or subtask is required. declaration=no_material_facts "
            "remains a legal exit, and ending/objecting still goes through "
            "resolve_super_link_handoff. If preparation is refused for budget or pause, stop "
            "and close the obligation instead of preparing again."
        )

    def _available_tools(self) -> tuple[str, ...]:
        if self.prepare_blocked:
            return tuple(n for n in HANDOFF_TOOLS if n != "prepare_super_link_evidence")
        return HANDOFF_TOOLS

    def result(self) -> dict[str, Any]:
        outcome = self.status.outcome
        if not self.resolved and outcome not in {"registration_failed", "missing"}:
            outcome = "missing"
        return {
            "outcome": outcome,
            "host_outcome": self.status.outcome,
            "outcome_version": self.status.outcome_version,
            "run_id": str(self.contract.run_id),
            "attempts": self.attempts,
            "error_code": self.error
            or self.status.error_code
            or ("handoff_not_resolved" if not self.resolved else None),
            "persisted": self.resolved or self.status.outcome in {"missing", "registration_failed"},
        }


def current_handoff() -> HandoffController | None:
    scope = get_current_execution_scope()
    candidate = scope.metadata.get(HANDOFF_KEY) if scope else None
    if not isinstance(candidate, HandoffController):
        return None
    if scope and scope.task_id == candidate.task_id and scope.role_id == candidate.role_id:
        return candidate
    return None


def bind_handoff(
    metadata: Mapping[str, Any], task_id: str, role_id: str
) -> HandoffController | None:
    value = metadata.get(HANDOFF_KEY)
    if value is None:
        return None
    if not isinstance(value, HandoffController):
        raise ValueError("invalid_handoff_capability")
    # The channel already bound the Run; metadata only cross-checks it when present.
    run_id = metadata.get("run_id")
    value.bind(task_id, str(run_id) if run_id else None, role_id)
    return value


#: A recovery Run reuses its own archived results; it must never repeat a
#: business side effect. Enforced in code for the coordinator and for every
#: sub-agent (their tool list is filtered from this same set), not by prompt.
RECOVERY_ALLOWED_TOOLS = frozenset(
    {
        # formal handoff / delivery
        "register_super_link_delivery",
        "resolve_super_link_handoff",
        "read_super_link_inbox",
        # Preparation is not itself a business side effect: it only packs bytes the
        # host already authorized, and its own gates stay in force — the channel
        # refuses ``prepare_evidence`` unless the Run advertised v3, and the host
        # still enforces permission, source kind, byte budget and per-Run attempt
        # limits. Excluding it here would make a v3 recovery Run unable to deliver
        # anything but a package-less claim.
        "prepare_super_link_evidence",
        # read-only research and market data
        "web_search",
        "web_fetch",
        "web_search_aligned",
        "web_fetch_aligned",
        "market_quote",
        "market_history",
        "market_financials",
        "market_resolve",
        "research_history",
        "corpus_search",
        "corpus_fetch",
        "corpus_inventory",
        "corpus_semantic_query",
        "corpus_submit_manifest",
        "data_coverage",
        "get_watch_targets",
        "investment_context",
        "position_sizing",
        "strategy_lint",
        "investment_position_sizing",
        "investment_strategy_lint",
        # local files and artifacts
        "read_file",
        "read_bound_evidence",
        "glob_search",
        "grep_search",
        "view_image",
        "download_file",
        "create_file",
        "write_file",
        # Scoped member -> team file handoff: the only legal source of
        # ``submit_report.attachments`` refs, so recovery must keep it.
        "publish_handoff",
        "file_editor_create",
        "file_editor_str_replace",
        "file_editor_view",
        # team coordination
        "create_subagent",
        "assign_task",
        "add_task",
        "update_task",
        "finish_planning",
        "collect_reports",
        "stop_subagent",
        # terminal answer of this workflow
        "deliver_answer",
        "finalize_answer",
        "submit_report",
    }
)


def recovery_allows(name: str) -> bool:
    """Fail closed: unknown tools are not available to a recovery Run."""
    return name in RECOVERY_ALLOWED_TOOLS


def is_recovery(controller: HandoffController | None) -> bool:
    return controller is not None and controller.contract.task_kind == "recovery"


def metadata_is_recovery(metadata: Mapping[str, Any]) -> bool:
    """Used before a node binds the controller, when only metadata is available."""
    return is_recovery(metadata.get(HANDOFF_KEY))


class HandoffObserver(BaseObserver):
    critical = True

    def __init__(
        self,
        controller: HandoffController,
        *,
        team: bool = False,
        deadline: float | None = None,
        reserve_s: float = 30,
    ) -> None:
        self.controller = controller
        self.team = team
        self.deadline = deadline
        self.reserve_s = reserve_s

    async def on_before_llm(self, ctx: TurnContext) -> Intervention | None:
        if self.team:
            from plugins.tools.task_board import in_planning

            if in_planning(ctx.task_id):
                return None
        c = current_handoff()
        if c is None or c is not self.controller or not c.required:
            return None
        c.restore_deadline()
        now = time.monotonic()
        remaining = wall_deadline_remaining_s()
        hard = now + remaining if remaining is not None else None
        limits = [v for v in (self.deadline, hard) if isinstance(v, (int, float))]
        c.deadline = min(limits) - self.reserve_s if limits else None
        if c._poll_turn != ctx.turn:
            await c.refresh()
            c._poll_turn = ctx.turn
        if not self.team and c.requested and c.resolved:
            return Intervention(
                allowed_tool_names=(),
                inject_messages=[
                    "The host confirmed the handoff outcome. Give the final answer and its limits."
                ],
            )
        if not self.team and (c.requested or ctx.turn >= ctx.max_turns - 2):
            return c.offer(ctx)
        return None

    async def on_llm_response(self, ctx: TurnContext) -> Intervention | None:
        if self.team:
            from plugins.tools.task_board import in_planning

            if in_planning(ctx.task_id):
                return None
        c = current_handoff()
        if c is None or c is not self.controller:
            return None
        c.restore_deadline()
        if not ctx.tool_calls and ctx.ai_text.strip() and not c.resolved:
            c.requested = True
            if c.can_retry(ctx):
                return Intervention(
                    continue_to_next_turn=True,
                    inject_messages=[
                        "A final answer cannot confirm the outstanding formal handoff. "
                        "Use the handoff tools or explicitly report its absence."
                    ],
                )
            c.exhausted = True
        return None

    async def on_tool_call(
        self,
        ctx: TurnContext,
        tool_call: dict[str, Any],
    ) -> ToolCallIntervention | None:
        c = current_handoff()
        if c is None or c is not self.controller or not c.required:
            return None
        name = tool_call.get("name")
        if is_recovery(c) and not recovery_allows(str(name)):
            return ToolCallIntervention(
                skip_with_result=(
                    "A recovery Run may reuse this Run's archived results only; "
                    "it must not repeat business side effects. Use read-only, "
                    "artifact or handoff tools instead."
                ),
                skip_is_error=True,
            )
        if c.prepare_blocked and name == "prepare_super_link_evidence":
            return ToolCallIntervention(
                skip_with_result=(
                    "Preparation already stopped ("
                    + c.prepare_blocked
                    + "); do not retry it. "
                    + c.stopped_guidance()
                ),
                skip_is_error=True,
            )
        if (c.exhausted and name in HANDOFF_TOOLS) or (
            not self.team and c.requested and c.resolved
        ):
            return ToolCallIntervention(
                skip_with_result="The handoff window is closed; preserve the final answer only.",
                skip_is_error=True,
            )
        scope = get_current_execution_scope()
        owned_task = scope.metadata.get("handoff_board_task_id") if scope else None
        if (
            name == "update_task"
            and owned_task
            and any(
                item.get("id") == owned_task
                for item in (tool_call.get("args") or {}).get("updates", [])
                if isinstance(item, dict)
            )
        ):
            return ToolCallIntervention(
                skip_with_result="The host-owned handoff task is settled by actual receipts only.",
                skip_is_error=True,
            )
        in_phase = c._offer_turn == ctx.turn and not c.resolved
        # Completion needs a host-confirmed outcome, exactly like
        # ``agent_team.delivery`` enforces. A stopped preparation is not a
        # credential: the Run must still close the obligation (or reach the
        # bounded exhaustion path) before final prose is accepted.
        if (in_phase and name not in HANDOFF_TOOLS) or (
            name == "deliver_answer" and not c.resolved and not c.exhausted
        ):
            c.requested = True
            return ToolCallIntervention(
                skip_with_result="Formal handoff is unconfirmed; use its tools before final prose.",
                skip_is_error=True,
            )
        return None

    async def on_tool_result(self, ctx: TurnContext, result: Any) -> None:
        """A budget or pause refusal ends preparation for this Run.

        Without this the window would keep offering the tool and the model would
        keep retrying a refused operation to satisfy a plan item.
        """
        c = current_handoff()
        if c is None or c is not self.controller or not c.required or c.prepare_blocked:
            return None
        if getattr(result, "name", None) != "prepare_super_link_evidence":
            return None
        try:
            payload = json.loads(getattr(result, "result", "") or "{}")
        except (TypeError, ValueError):
            return None
        error = payload.get("error") if isinstance(payload, dict) else None
        if error in PREPARE_BLOCKING_ERRORS:
            c.prepare_blocked = str(error)
        return None

    async def on_loop_end(self, result: AgentLoopResult) -> None:
        self.controller.restore_deadline()
        result.metadata["handoff"] = self.controller.result()

    async def on_loop_cancelled(self) -> None:
        self.controller.restore_deadline()


__all__ = [
    "HANDOFF_KEY",
    "RECOVERY_ALLOWED_TOOLS",
    "HandoffContract",
    "HandoffController",
    "HandoffObserver",
    "HandoffPort",
    "HandoffStatus",
    "bind_handoff",
    "current_handoff",
    "is_recovery",
    "metadata_is_recovery",
    "recovery_allows",
]
