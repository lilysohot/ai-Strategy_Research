"""Terminate the main-agent loop on a plain-text, no-tool turn."""

from __future__ import annotations

import logging
from typing import Any

from frontier_agent.core.execution_context import get_current_execution_scope
from frontier_agent.core.loop_types import BaseObserver, Intervention, TurnContext
from plugins.corpus.final_delivery import corpus_citation_readability_issue
from plugins.tools._bus_scope import resolve_bus_task_id
from plugins.tools.finalize_answer import finalize_gate
from plugins.tools.task_board import complete_delivery_tasks

logger = logging.getLogger(__name__)

_TRUNCATED_FINISH_REASONS = frozenset({"length", "max_tokens"})


def _write_accepted_record(scope: Any, text: str) -> None:
    """Commit the same normalized delivery record as ``deliver_answer``.

    This runs *before* the loop is told to stop: a bare-text answer must pass
    through the delivery record, not get an "accepted" note appended after the
    fact. A member report's old corpus conclusions are deliberately not reused.
    """
    from workflows.agent_team.delivery import (
        _DELIVERED_KEY,
        _DELIVERY_RECORD_KEY,
        _accepted_delivery_record,
        _content_sha256,
        _record_audit,
    )

    record = _accepted_delivery_record(
        content=text,
        version=1,
        corpus_conclusions=None,
        items=[],
        checks=[],
        manifest_committed=False,
    )
    record["channel"] = "bare_text"
    record["evidence_rebound"] = False
    scope.metadata[_DELIVERY_RECORD_KEY] = record
    scope.metadata[_DELIVERED_KEY] = text
    _record_audit(
        scope,
        "accepted",
        version=record["version"],
        content_sha256=_content_sha256(text),
        disposition_ids=[],
        check_ids=[],
        channel="bare_text",
        evidence_rebound=False,
    )


class BareTextFinalizeObserver(BaseObserver):
    critical = True

    def __init__(self) -> None:
        self._readability_repair_offered = False
        self._tool_text_correction_offered = False

    async def on_llm_response(self, ctx: TurnContext) -> Intervention | None:
        if ctx.tool_calls:
            # Further work may change the evidence. Do not revive an older
            # rejected draft if a later tool/model turn runs out of time.
            if isinstance(ctx.metadata, dict):
                ctx.metadata.pop("final_answer_candidate", None)
            return None
        text = (ctx.ai_text or "").strip()
        if not text:
            # Nothing said and no tool — let the loop's no-tool recovery nudge.
            return None

        from workflows._shared.handoff import (
            current_handoff,
            tool_text_guidance,
            unresolved_tool_text,
        )
        from workflows.agent_team.handoff import settle_bare_text_handoff

        handoff = current_handoff()
        if handoff is not None and (
            handoff.corrected_this_response(ctx) or handoff.prompted_this_response(ctx)
        ):
            # ``HandoffObserver`` already answered *this reply* — with the single
            # protocol correction or with a reminder. Accepting the body here
            # would either record unexecuted markup as the deliverable or settle
            # while the handoff is still pending (``handoff_dispositions`` would
            # refuse with ``handoff_pending``). The check is per reply, not per
            # turn: the kernel rolls ``turn`` back for ``continue_to_next_turn``.
            return Intervention(continue_to_next_turn=True)
        if handoff is None:
            leaked = unresolved_tool_text(text)
            if leaked is not None and not self._tool_text_correction_offered:
                # No handoff contract to hold the counter; this Run still must
                # not publish a receipt for a call that never ran.
                self._tool_text_correction_offered = True
                return Intervention(
                    continue_to_next_turn=True,
                    inject_messages=[tool_text_guidance(leaked)],
                )
        if handoff is not None and not handoff.resolved:
            # Prompts are bounded separately from real register/resolve requests,
            # so a bare-text nudge never spends the registration budget. A
            # reminder is issued once per reply and capped by
            # ``MAX_HANDOFF_PROMPTS``; only when those are truly spent does this
            # body fall through to the bounded ``blocked + gap`` close below.
            if handoff.claim_new_prompt(ctx):
                handoff.requested = True
                return Intervention(continue_to_next_turn=True)
            # Reminders are spent, not the window: a register/resolve that
            # arrives later is still accepted.
            if not handoff.window_open(ctx):
                handoff.exhausted = True

        # A truncated body is an UNFINISHED CANDIDATE, never a publication.
        # This must precede the gate and the last-turn bypass: even with every
        # task resolved, finishing here would end the run on a cut-off answer.
        if str(ctx.metadata.get("finish_reason") or "") in _TRUNCATED_FINISH_REASONS:
            ctx.metadata["final_answer_candidate"] = text
            ctx.metadata["delivery_candidate_status"] = "unfinished"
            return None

        # Repair before accepting/binding the body. Never strip receipts from an
        # already checked passage or discard useful evidence at budget exhaustion.
        last_turn = ctx.turn >= ctx.max_turns - 1
        readability_issue = corpus_citation_readability_issue(text)
        if readability_issue:
            ctx.metadata["corpus_citation_readability"] = "unresolved"
            if not self._readability_repair_offered and not last_turn:
                self._readability_repair_offered = True
                ctx.metadata["final_answer_candidate"] = text
                return Intervention(
                    continue_to_next_turn=True,
                    inject_messages=[readability_issue],
                )
        else:
            ctx.metadata.pop("corpus_citation_readability", None)

        scope = get_current_execution_scope()
        err = finalize_gate(
            ctx.task_id,
            text,
            bus_task_id=resolve_bus_task_id(scope) if scope is not None else None,
        )
        # On the very last turn tools are stripped (LastTurnForcer), so the only
        # way to emit anything is plain text; accept it rather than lose the
        # answer to a max_turns stop even if the gate would otherwise block.
        if err and not last_turn:
            if isinstance(ctx.metadata, dict):
                ctx.metadata["final_answer_candidate"] = text
            return Intervention(continue_to_next_turn=True, inject_messages=[err])

        if scope is not None:
            await settle_bare_text_handoff()
            _write_accepted_record(scope, text)
        if isinstance(ctx.metadata, dict):
            ctx.metadata["final_answer"] = text
            ctx.metadata["final_answer_confidence"] = 1.0
        complete_delivery_tasks(ctx.task_id)
        logger.info(
            "BareTextFinalizeObserver latched: turn=%d, len=%d, gate=%s",
            ctx.turn,
            len(text),
            "bypassed(last_turn)" if err else "passed",
        )
        return Intervention(stop_reason="final_answer")
