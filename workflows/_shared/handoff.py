"""Opt-in completion contract. The host port, never model prose, owns receipts.

This module has no server/database imports. A controller belongs to exactly one
main execution scope; planning, members and reporter loops cannot inherit it.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import weakref
from collections.abc import Mapping
from functools import lru_cache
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
#: Tools whose invocation is a *real* handoff request. Only these spend the
#: registration budget; an offered window, a source read or a refused tool does
#: not (field Run 4a2e4c84 closed its window after two such non-requests).
_REGISTRATION_TOOLS = frozenset({"register_super_link_delivery", "resolve_super_link_handoff"})
#: How many real register/resolve requests one Run may issue before the window
#: closes with an unconfirmed delivery.
MAX_REGISTRATION_ATTEMPTS = 2
#: Injected "handoff pending" prompts are bounded separately. The value mirrors
#: the host's MAX_PREPARE_ATTEMPTS_PER_RUN: moving the counter to the request
#: boundary must not let a Run dither through the whole turn budget.
MAX_HANDOFF_PROMPTS = 6
#: How many times a Run is told its tool-call markup was written as prose. One
#: attempt is enough to establish the protocol or name an unavailable action; a
#: second identical nudge only spends turns, and this counter is deliberately
#: independent of prompts and registration attempts.
MAX_TOOL_TEXT_CORRECTIONS = 1

#: Field Run 4a2e4c84, turn 14: the model answered with
#: ``<create_file><path>…</path><data>…</data></create_file>`` and
#: ``tool_calls=[]``. Nothing in this repository executes that markup — the
#: kernel dispatches only parsed calls — but the unfinished turn must not be
#: read as "the file exists" or as the Run's final answer.
_TOOL_TEXT_GUIDANCE = (
    "Your previous reply wrote tool-call markup as plain text (for example "
    "`<{name}>`). No such call was executed: no file, receipt or other side "
    "effect was produced, and no result may be claimed for it. If the action is "
    "still needed, re-issue it as a native tool call with complete arguments. "
    "If it cannot be executed in this Run, do not restate it as done: use the "
    "handoff tools to close the handoff, or state the gap explicitly."
)
#: Fenced and inline code are documentation, not intent: a model explaining the
#: protocol (``Use the <tool_call> tag``) must not be told its example was a
#: failed call.
_FENCED_BLOCK_RE = re.compile(r"(```[^\n]*\n[\s\S]*?```|~~~[^\n]*\n[\s\S]*?~~~)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
#: Envelope tags that carry a call or a receipt. A bare opening tag is prose
#: about the protocol; only a closed block expresses a call.
_TOOL_ENVELOPE_TAGS = frozenset({"tool_call", "tool_response", "tool_result"})
_FUNCTION_TAG = "function"
_OPEN_TAG_RE = re.compile(r"<\s*([A-Za-z_][A-Za-z0-9_]*)\b[^>]*>")


@lru_cache(maxsize=1)
def _builtin_tool_names() -> frozenset[str]:
    from plugins.tools import get_builtin_tools

    return frozenset(get_builtin_tools())


def unresolved_tool_text(text: str) -> str | None:
    """Name the tool whose call was written as prose, or ``None``.

    Detection is deliberately narrow, because the alternative — withholding
    every no-tool turn — would turn a formatting slip into a lost answer. Only
    a *closed* block counts, and code spans are documentation: a bare
    ``<tool_call>`` mention, an unclosed literal, or a fenced example is prose.
    """
    if not text or "<" not in text:
        return None
    names = _builtin_tool_names()
    prose = "".join(
        part for index, part in enumerate(_FENCED_BLOCK_RE.split(text)) if index % 2 == 0
    )
    prose = _INLINE_CODE_RE.sub(" ", prose)
    lowered = prose.lower()
    for match in _OPEN_TAG_RE.finditer(prose):
        name = match.group(1)
        lowered_name = name.lower()
        rest = lowered[match.end() :]
        if lowered_name == _FUNCTION_TAG:
            # ``<function=name><parameter=…>`` is the call form; ``<function>``
            # alone is a word wrapped in angle brackets.
            if "=" in match.group(0) and "</function>" in rest:
                return name
            continue
        if f"</{lowered_name}>" not in rest:
            continue
        if lowered_name in _TOOL_ENVELOPE_TAGS or name in names:
            return name
    return None


def tool_text_guidance(name: str) -> str:
    """The single correction message, shared by the handoff and team observers."""
    return _TOOL_TEXT_GUIDANCE.format(name=name)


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
        #: Real register/resolve requests issued by this Run. Prompts, reads and
        #: refused tools never increment it (F02, 2026-11-27).
        self.attempts = 0
        #: Injected handoff prompts, bounded independently of the requests.
        self.prompts = 0
        self.exhausted = False
        #: Bounded protocol corrections issued for tool markup written as prose.
        #: Independent of prompts and registration attempts: a formatting slip
        #: must not close the window or spend the delivery budget (F03).
        self.tool_text_corrections = 0
        #: The response that already consumed the correction. This is a *response*
        #: identity, not a turn: the kernel rolls ``turn`` back for
        #: ``continue_to_next_turn``, so several responses share one turn number
        #: and keying on it kept every later reply in the correction branch.
        self._corrected_response: weakref.ReferenceType[Any] | None = None
        #: The reply that already received a handoff reminder, for the same
        #: reason: the turn number cannot identify a reply.
        self._prompted_response: weakref.ReferenceType[Any] | None = None
        #: Set when the host refused preparation for budget/pause. The window then
        #: stops offering the tool, so a plan cannot loop on a dead operation.
        self.prepare_blocked: str | None = None
        self.deadline: float | None = None
        self._poll_turn: int | None = None
        self._offer_turn: int | None = None
        self._prompt_turn: int | None = None
        #: Execution identities already charged, so one request seen by several
        #: callbacks cannot spend the budget twice. Keys are the loop-minted
        #: ``execution_id``, never the model's per-message ``tool_call_id``.
        self._charged_executions: set[str] = set()
        #: Executions reserved at ``on_tool_call`` for the same-batch cap. A
        #: result that was skipped/cancelled is refunded instead of charged,
        #: because a request another observer refused never reached the host.
        self._reserved_executions: set[str] = set()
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

    @property
    def registration_attempts_exhausted(self) -> bool:
        """True once the Run has issued all the real requests it may issue."""
        return self.attempts >= MAX_REGISTRATION_ATTEMPTS

    @property
    def prompts_exhausted(self) -> bool:
        """True when no further handoff reminder may be injected.

        This is deliberately **not** a closed window: the Run may still issue a
        real register/resolve request until the deadline, the last turn or the
        registration budget ends it.
        """
        return self.prompts >= MAX_HANDOFF_PROMPTS

    def window_open(self, ctx: TurnContext) -> bool:
        """Whether a real register/resolve request may still be attempted."""
        return (
            not self.exhausted
            and not self.registration_attempts_exhausted
            and ctx.turn < ctx.max_turns - 1
            and (self.deadline is None or time.monotonic() < self.deadline)
        )

    def claim_prompt(self, ctx: TurnContext) -> bool:
        """Spend one bounded handoff prompt, at most once per turn.

        ``False`` means the Run has had every reminder it is going to get. It does
        not close the window by itself: a real request may still be issued until
        the deadline, the last turn or the registration budget ends it.
        """
        if self.prompts_exhausted or not self.window_open(ctx):
            return False
        if self._prompt_turn != ctx.turn:
            self.prompts += 1
            self._prompt_turn = ctx.turn
        return True

    def claim_new_prompt(self, ctx: TurnContext) -> bool:
        """Prompt once per reply, bounded by ``MAX_HANDOFF_PROMPTS``.

        Used by the bare-text response path, where ``True`` means "ask for
        another model call". The reply is the key, not the turn: a
        ``continue_to_next_turn`` rolls ``turn`` back, so a turn key either
        prompts forever for one reply or stops after a single reminder and never
        reaches the bounded ``blocked + gap`` close. ``prompts`` keeps its single
        meaning — reminders the Run is allowed to spend.
        """
        if self.prompts_exhausted or not self.window_open(ctx):
            return False
        if self.prompted_this_response(ctx):
            return False
        self.prompts += 1
        self._prompted_response = weakref.ref(ctx)
        return True

    def prompted_this_response(self, ctx: TurnContext) -> bool:
        """Whether *this* reply already received a reminder (from any observer).

        A second observer in the same pass must not settle the delivery while
        the first has just asked for another turn: ``handoff_dispositions``
        would refuse it as ``handoff_pending`` mid-run.
        """
        ref = self._prompted_response
        return ref is not None and ref() is ctx

    def claim_tool_text_correction(self, ctx: TurnContext) -> bool:
        """Spend the single bounded "that was not a tool call" correction.

        Two separate scopes: ``tool_text_corrections`` is the Run-level quota,
        while ``_corrected_response`` says which reply already consumed it. At
        most one observer may answer a reply, so the handoff observer and the
        team bare-text observer cannot both nudge for the same unfinished turn.
        ``False`` means either this reply was already answered or the Run has no
        correction left; that never closes the window, it just returns the reply
        to the ordinary plain-text path.
        """
        if self.corrected_this_response(ctx):
            return False
        if self.tool_text_corrections >= MAX_TOOL_TEXT_CORRECTIONS:
            return False
        self.tool_text_corrections += 1
        self._corrected_response = weakref.ref(ctx)
        return True

    def corrected_this_response(self, ctx: TurnContext) -> bool:
        """Whether *this* reply is the one the correction already answered.

        The turn number is not usable as a key: ``continue_to_next_turn`` rolls
        it back, so the next reply arrives with the same value.
        """
        ref = self._corrected_response
        return ref is not None and ref() is ctx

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
        if not self.claim_prompt(ctx):
            # No reminder is spent here, and the window stays open for a real
            # request unless its own limits (deadline/turn/attempts) ended it.
            if not self.window_open(ctx):
                self.exhausted = True
            return None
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
            # Real requests only; the prompt budget is reported separately so a
            # missing delivery can be diagnosed without guessing which bound hit.
            "attempts": self.attempts,
            "prompts": self.prompts,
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
        "market_index_activity",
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
        # A reservation belongs to one tool batch. Results are consumed before
        # the next model call, so anything still reserved here is a dropped
        # result and must not block a later request forever.
        c._reserved_executions.clear()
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
            leaked = unresolved_tool_text(ctx.ai_text)
            if leaked is not None and c.claim_tool_text_correction(ctx):
                # Not a closing intent: nothing ran, so ``requested`` stays false
                # and no prompt or registration budget is spent. The next turn
                # either issues the real call or falls through to the ordinary
                # plain-text path, which keeps the handoff obligation intact.
                return Intervention(
                    continue_to_next_turn=True,
                    inject_messages=[tool_text_guidance(leaked)],
                )
            c.requested = True
            if c.claim_new_prompt(ctx):
                return Intervention(
                    continue_to_next_turn=True,
                    inject_messages=[
                        "A final answer cannot confirm the outstanding formal handoff. "
                        "Use the handoff tools or explicitly report its absence."
                    ],
                )
            # Reminders are spent. That is not a closed registration window:
            # only the deadline, the last turn or the request budget may close
            # it. Ending here without a receipt is honest, and a register call
            # that arrives anyway is still accepted.
            if not c.window_open(ctx):
                c.exhausted = True
        return None

    @staticmethod
    def _execution_key(item: Any) -> str:
        """The loop-minted per-execution identity, never the model's call id.

        ``tool_call_id`` is reused by some parsers across turns and may be
        missing entirely; using it as a budget key either under-counts new
        executions or skips the same-batch reservation. The kernel assigns
        ``execution_id`` before observer hooks, so it is stable between the
        request and its result and unique per execution.
        """
        if isinstance(item, dict):
            return str(item.get("execution_id") or "")
        return str(getattr(item, "execution_id", "") or "")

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
        if name in _REGISTRATION_TOOLS:
            # Reserve, do not charge: another observer may still refuse this
            # call, and a request that never reached the host must not spend the
            # budget. ``on_tool_result`` either charges it (executed) or refunds
            # it (skipped/cancelled/dedup).
            if c.registration_attempts_exhausted:
                c.exhausted = True
                return ToolCallIntervention(
                    skip_with_result=(
                        "The handoff window is closed after "
                        f"{MAX_REGISTRATION_ATTEMPTS} registration attempts; "
                        "preserve the final answer and its limits."
                    ),
                    skip_is_error=True,
                )
            execution_id = self._execution_key(tool_call)
            if execution_id and execution_id in c._charged_executions:
                return None  # replay of an already charged execution
            if c.attempts + len(c._reserved_executions) >= MAX_REGISTRATION_ATTEMPTS:
                return ToolCallIntervention(
                    skip_with_result=(
                        "This turn already has the maximum number of handoff "
                        "requests in flight; wait for their results before retrying."
                    ),
                    skip_is_error=True,
                )
            if execution_id:
                c._reserved_executions.add(execution_id)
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
            name == "deliver_answer"
            and not c.resolved
            and not c.exhausted
            and not c.prompts_exhausted
        ):
            c.requested = True
            return ToolCallIntervention(
                skip_with_result="Formal handoff is unconfirmed; use its tools before final prose.",
                skip_is_error=True,
            )
        return None

    async def on_tool_result(self, ctx: TurnContext, result: Any) -> None:
        """Charge a registration only once the tool actually executed.

        A budget or pause refusal ends preparation for this Run. Without that the
        window would keep offering the tool and the model would keep retrying a
        refused operation to satisfy a plan item.
        """
        c = current_handoff()
        if c is None or c is not self.controller or not c.required:
            return None
        name = str(getattr(result, "name", "") or "")
        if name in _REGISTRATION_TOOLS:
            execution_id = self._execution_key(result)
            if execution_id:
                c._reserved_executions.discard(execution_id)
            status = getattr(result, "execution_status", None)
            # The request reached the tool body (success or failure both count).
            # Skipped/cancelled calls never did, and a dedup reference points at
            # an execution already charged.
            if status not in {"skipped", "cancelled", "dedup_ref"} and (
                not execution_id or execution_id not in c._charged_executions
            ):
                if execution_id:
                    c._charged_executions.add(execution_id)
                c.attempts += 1
                if c.registration_attempts_exhausted:
                    c.exhausted = True
            return None
        if c.prepare_blocked:
            return None
        if name != "prepare_super_link_evidence":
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
    "MAX_HANDOFF_PROMPTS",
    "MAX_REGISTRATION_ATTEMPTS",
    "MAX_TOOL_TEXT_CORRECTIONS",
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
    "tool_text_guidance",
    "unresolved_tool_text",
]
