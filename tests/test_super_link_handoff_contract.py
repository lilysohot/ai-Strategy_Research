"""Real feedback/registration plus opt-in completion. No API or live provider.

Task 03 injects the host contract explicitly; task 04 will persist and advertise
it. Snapshot receipts below are read from real registered rows, never prose.
"""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from frontier_agent.core.execution_context import (
    ExecutionScope,
    get_current_execution_scope,
    reset_current_execution_scope,
    set_current_execution_scope,
)
from frontier_agent.core.llm import LLMResponse
from frontier_agent.core.loop_types import LoopConfig
from frontier_agent.core.runtime.loop.agent_loop import run_agent_loop
from plugins.tools.super_link import register_super_link_delivery
from plugins.tools.task_board import snapshot_tasks
from server.super_link import coordination, events, runtime, service
from server.super_link import models as sl
from server.super_link.bridge import DeliveryBridge
from server.super_link.contracts import DeliveryContent
from tests.test_super_link import make_run, published
from tests.test_super_link_runtime import case as _case
from tests.test_team_atomic_delivery import delivery_run as _delivery_run
from tests.test_team_atomic_delivery import prepare
from workflows._shared.handoff import (
    HANDOFF_KEY,
    HandoffContract,
    HandoffController,
    HandoffObserver,
)
from workflows.agent_team.delivery import TeamDeliveryObserver, deliver_answer
from workflows.agent_team.observers.bare_text_finalize import BareTextFinalizeObserver

case = _case
delivery_run = _delivery_run


@pytest.fixture
async def correction_channel(case, monkeypatch):
    sessions, uid, pair = case
    first = await make_run(sessions, uid, pair)
    message_id = await published(
        sessions,
        first,
        pair.single_id,
        content=DeliveryContent(body="Original evidence needs correction", requests_execution=True),
    )
    async with sessions.begin() as session:
        await service.receive(session, message_id)
        await events.seal_changes(session)

    async def inspect(_):
        return coordination.Inspection(verdict="incomplete", explanation="Evidence missing")

    await coordination.inspect_delivery(message_id, inspect, reviewer="offline-contract-test")
    correction = await coordination.accept_feedback(message_id)
    assert correction is not None
    context = await runtime.prepare(correction, None)
    async with sessions() as session:
        original = await session.get(sl.SuperLinkMessage, message_id)
        contract = HandoffContract(
            contract_version=1,
            run_id=correction,
            space_id=pair.space_id,
            participant_id=pair.team_id,
            recipient_id=pair.single_id,
            role="team",
            goal_version=original.goal_version,
            task_kind="feedback",
            obligation="resolve_handoff",
            request_id=original.request_id,
            source_message_id=message_id,
            review_number=1,
            expected_relation="revision",
            root_run_id=correction,
        )

    class DatabasePort:
        async def snapshot(self):
            async with sessions() as session:
                row = await session.scalar(
                    select(sl.SuperLinkMessage).where(
                        sl.SuperLinkMessage.source_run_id == correction,
                    )
                )
                status = {"outcome": "pending", "outcome_version": 1}
                if row:
                    status = {
                        "outcome": "registered",
                        "outcome_version": 2,
                        "receipt": {
                            "message_id": str(row.id),
                            "source_run_id": str(row.source_run_id),
                            "space_id": str(row.space_id),
                            "sender_id": str(row.sender_id),
                            "recipient_id": str(row.recipient_id),
                            "goal_version": row.goal_version,
                            "request_id": str(row.request_id),
                            "in_reply_to": str(row.in_reply_to) if row.in_reply_to else None,
                            "revises_message_id": str(row.revises_message_id)
                            if row.revises_message_id
                            else None,
                        },
                    }
                return {"ok": True, "contract": contract.model_dump(mode="json"), "status": status}

    context[HANDOFF_KEY] = HandoffController(contract, DatabasePort())
    bridge = DeliveryBridge(correction)
    monkeypatch.setenv("FRONTIER_SUPER_LINK_CHANNEL", await bridge.start())
    try:
        yield sessions, pair, message_id, correction, context
    finally:
        await bridge.close()


class FinalAnswerClient:
    model = "offline-scripted"

    def __init__(self):
        self.calls = 0
        self.offered = []

    async def chat(self, messages, **kwargs):
        self.calls += 1
        names = [t["function"]["name"] for t in kwargs["tools"]]
        self.offered.append(names)
        # Bound runtime budget prevents an infinite scripted rejection loop.
        if self.calls > 1:
            return LLMResponse(content="Unable to confirm a registered revision.", tool_calls=[])
        return LLMResponse(
            content="",
            tool_calls=[
                {
                    "id": "finish",
                    "type": "function",
                    "function": {
                        "name": "deliver_answer",
                        "arguments": json.dumps(
                            {
                                "content": "Revision already registered for Single.",
                                "updates": [
                                    {"id": "t1", "resolution": "resolved", "notes": "Check passed"},
                                    {
                                        "id": "t2",
                                        "resolution": "resolved",
                                        "notes": "Revision registered",
                                    },
                                ],
                            }
                        ),
                    },
                }
            ],
            finish_reason="tool_calls",
        )


async def finish_team(delivery_run, monkeypatch, client, context=None):
    bus, budget = delivery_run
    await prepare(bus)
    monkeypatch.setattr(
        "workflows.agent_team.delivery.time", SimpleNamespace(monotonic=lambda: 100)
    )
    scope_metadata = dict(get_current_execution_scope().metadata)
    observers = [TeamDeliveryObserver(budget), BareTextFinalizeObserver()]
    if context:
        controller = context[HANDOFF_KEY]
        controller.bind("run", str(controller.contract.run_id), "agent_team_main")
        scope_metadata[HANDOFF_KEY] = controller
        observers.insert(0, HandoffObserver(controller, team=True))
    return await run_agent_loop(
        llm=client,
        system_prompt="Answer the current task",
        user_message="Register the corrected delivery before claiming completion. "
        + (json.dumps({k: v for k, v in context.items() if k != HANDOFF_KEY}) if context else ""),
        config=LoopConfig(task_id="run", role_id="agent_team_main", max_turns=3),
        scope_metadata=scope_metadata,
        tools=[register_super_link_delivery, deliver_answer] if context else [deliver_answer],
        observers=observers,
    )


async def test_pending_correction_keeps_registration_at_team_finish(
    correction_channel,
    delivery_run,
    monkeypatch,
):
    *_, context = correction_channel
    client = FinalAnswerClient()
    await finish_team(delivery_run, monkeypatch, client, context)
    assert "register_super_link_delivery" in client.offered[0], (
        "Pending correction lost registration capability at the final-answer boundary"
    )


async def test_unregistered_correction_cannot_be_resolved_by_final_prose(
    correction_channel,
    delivery_run,
    monkeypatch,
):
    sessions, _, _, correction, context = correction_channel
    result = await finish_team(delivery_run, monkeypatch, FinalAnswerClient(), context)
    async with sessions() as session:
        registered = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkMessage)
            .where(
                sl.SuperLinkMessage.source_run_id == correction,
            )
        )
    assert registered == 0  # No model registration call or forged success receipt.
    assert result.metadata["handoff"]["outcome"] == "missing"
    assert result.metadata["handoff"]["persisted"] is False
    # Formal handoff has a separate host-owned task. Local answer/file tasks
    # keep their original semantics and cannot prove registration.
    assert snapshot_tasks("run")[-1]["resolution"] == "blocked"


async def test_same_correction_can_register_through_actual_capability_channel(correction_channel):
    sessions, pair, original, correction, _ = correction_channel
    token = set_current_execution_scope(ExecutionScope(task_id="run", role_id="agent_team_main"))
    try:
        response = json.loads(
            await register_super_link_delivery.func(
                recipient_id=str(pair.single_id),
                registration_key="bfeec1ed-6b6e-45e5-941d-52d7a6c590ef",
                body="Corrected evidence and remaining limits",
                requests_execution=True,
                revises_message_id=str(original),
            )
        )
    finally:
        reset_current_execution_scope(token)
    assert response["ok"] and response["state"] == "registered"
    assert response["published"] is False
    async with sessions() as session:
        revision = await session.scalar(
            select(sl.SuperLinkMessage).where(
                sl.SuperLinkMessage.source_run_id == correction,
            )
        )
        assert revision.revises_message_id == original
        assert revision.recipient_id == pair.single_id
        assert await session.get(sl.SuperLinkExecution, revision.id) is None


async def test_unbound_team_retains_one_generation_atomic_final_answer(delivery_run, monkeypatch):
    monkeypatch.delenv("FRONTIER_SUPER_LINK_CHANNEL", raising=False)
    client = FinalAnswerClient()
    result = await finish_team(delivery_run, monkeypatch, client)
    assert result.stopped_by == "final_answer"
    assert client.calls == 1
    assert client.offered == [["deliver_answer"]]
    assert [task["resolution"] for task in snapshot_tasks("run")] == ["resolved", "resolved"]


async def test_registered_revision_unlocks_final_answer_without_publishing(
    correction_channel,
    delivery_run,
    monkeypatch,
):
    sessions, pair, original, correction, context = correction_channel

    class RegisterThenFinish(FinalAnswerClient):
        async def chat(self, messages, **kwargs):
            if not self.offered:
                self.offered.append([t["function"]["name"] for t in kwargs["tools"]])
                return LLMResponse(
                    content="",
                    tool_calls=[
                        {
                            "id": "register",
                            "type": "function",
                            "function": {
                                "name": "register_super_link_delivery",
                                "arguments": json.dumps(
                                    {
                                        "recipient_id": str(pair.single_id),
                                        "registration_key": "bfeec1ed-6b6e-45e5-941d-52d7a6c590ef",
                                        "body": "Corrected source evidence with its remaining limits",
                                        "revises_message_id": str(original),
                                        "requests_execution": True,
                                    }
                                ),
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                )
            return await super().chat(messages, **kwargs)

    client = RegisterThenFinish()
    result = await finish_team(delivery_run, monkeypatch, client, context)
    assert result.stopped_by == "final_answer"
    assert result.metadata["handoff"]["outcome"] == "registered"
    assert client.offered[-1] == ["deliver_answer"]
    assert all(t["resolution"] == "resolved" for t in snapshot_tasks("run"))
    async with sessions() as session:
        row = await session.scalar(
            select(sl.SuperLinkMessage).where(
                sl.SuperLinkMessage.source_run_id == correction,
            )
        )
        assert row.state == "registered" and row.revises_message_id == original
        assert await session.get(sl.SuperLinkExecution, row.id) is None


async def test_bound_handoff_does_not_preempt_required_file_publisher(
    correction_channel,
    delivery_run,
    monkeypatch,
):
    from plugins.tools._bus_scope import SWARM_SCOPE_KEY
    from tests.test_team_atomic_delivery import turn_context

    *_, context = correction_channel
    c = context[HANDOFF_KEY]
    c.bind("run", str(c.contract.run_id), "agent_team_main")
    bus, budget = delivery_run
    await prepare(bus)
    original = get_current_execution_scope()
    original.metadata[
        SWARM_SCOPE_KEY
    ].original_question = "Write final report to /outputs/report.md"
    token = set_current_execution_scope(
        ExecutionScope(
            task_id="run",
            role_id="agent_team_main",
            metadata={**original.metadata, HANDOFF_KEY: c},
        )
    )
    monkeypatch.setattr(
        "workflows.agent_team.delivery.time", SimpleNamespace(monotonic=lambda: 100)
    )
    try:
        iv = await TeamDeliveryObserver(budget).on_before_llm(turn_context())
        assert iv is None
        assert c.attempts == 0 and not c.exhausted
    finally:
        reset_current_execution_scope(token)


async def test_handoff_is_not_opened_during_planning(correction_channel, delivery_run):
    from plugins.tools.task_board import force_finish_planning, start_planning
    from tests.test_team_atomic_delivery import turn_context

    *_, context = correction_channel
    c = context[HANDOFF_KEY]
    c.bind("run", str(c.contract.run_id), "agent_team_main")
    original = get_current_execution_scope()
    token = set_current_execution_scope(
        ExecutionScope(
            task_id="run",
            role_id="agent_team_main",
            metadata={**original.metadata, HANDOFF_KEY: c},
        )
    )
    start_planning("run")
    try:
        assert await HandoffObserver(c, team=True).on_before_llm(turn_context()) is None
        assert await TeamDeliveryObserver(delivery_run[1]).on_before_llm(turn_context()) is None
        assert not snapshot_tasks("run") and c.attempts == 0
    finally:
        force_finish_planning("run")
        reset_current_execution_scope(token)


async def test_plain_text_finish_can_open_handoff_when_no_member_work_is_needed(
    correction_channel,
    delivery_run,
    monkeypatch,
):
    from tests.test_team_atomic_delivery import turn_context

    *_, context = correction_channel
    c = context[HANDOFF_KEY]
    c.bind("run", str(c.contract.run_id), "agent_team_main")
    c.requested = True
    original = get_current_execution_scope()
    token = set_current_execution_scope(
        ExecutionScope(
            task_id="run",
            role_id="agent_team_main",
            metadata={**original.metadata, HANDOFF_KEY: c},
        )
    )
    monkeypatch.setattr(
        "workflows.agent_team.delivery.time", SimpleNamespace(monotonic=lambda: 100)
    )
    try:
        iv = await TeamDeliveryObserver(delivery_run[1]).on_before_llm(turn_context())
        assert "register_super_link_delivery" in iv.allowed_tool_names
        # Opening the window spends a prompt, not a registration attempt.
        assert c.prompts == 1 and c.attempts == 0
    finally:
        reset_current_execution_scope(token)


async def test_unassessed_collected_work_keeps_research_freedom_until_finish_requested(
    correction_channel,
    delivery_run,
    monkeypatch,
):
    from plugins.tools.task_board import add_task, bind_assignment
    from tests.test_team_atomic_delivery import turn_context

    *_, context = correction_channel
    c = context[HANDOFF_KEY]
    c.bind("run", str(c.contract.run_id), "agent_team_main")
    bus, budget = delivery_run
    await prepare(bus)
    await add_task.func(
        [{"description": "Assess whether the findings answer the original question"}]
    )
    bind_assignment("run", ["t3"], "reviewer", "j1")
    original = get_current_execution_scope()
    token = set_current_execution_scope(
        ExecutionScope(
            task_id="run",
            role_id="agent_team_main",
            metadata={**original.metadata, HANDOFF_KEY: c},
        )
    )
    monkeypatch.setattr(
        "workflows.agent_team.delivery.time", SimpleNamespace(monotonic=lambda: 100)
    )
    try:
        observer = TeamDeliveryObserver(budget)
        ctx = turn_context()
        iv = await observer.on_before_llm(ctx)
        assert "delivery available" in " ".join(iv.inject_messages)
        assert iv.allowed_tool_names is None and c.attempts == 0
        c.requested = True
        ctx.turn += 1
        iv = await observer.on_before_llm(ctx)
        assert "register_super_link_delivery" in iv.allowed_tool_names
        assert c.prompts == 1 and c.attempts == 0
    finally:
        reset_current_execution_scope(token)
