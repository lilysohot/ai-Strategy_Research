"""Completion contract behavior across real loops, transport, and adversarial receipts."""

import asyncio
import copy
import json
import time
from contextlib import contextmanager
from uuid import uuid4

import pytest

from frontier_agent.components.agent_bus import AgentBus
from frontier_agent.core.execution_context import (
    ExecutionScope,
    reset_current_execution_scope,
    set_current_execution_scope,
)
from frontier_agent.core.llm import LLMResponse
from frontier_agent.core.loop_types import (
    WALL_DEADLINE_MONOTONIC_KEY,
    BaseObserver,
    LoopConfig,
    LoopPolicy,
    ToolCallIntervention,
    ToolResult,
)
from frontier_agent.core.runtime import registry
from frontier_agent.core.runtime.loop.agent_loop import _execute_tool_batch, run_agent_loop
from frontier_agent.core.tool import Tool
from plugins.tools.super_link import resolve_super_link_handoff
from plugins.tools.task_board import clear_board, snapshot_tasks
from tests.test_team_atomic_delivery import turn_context
from workflows._shared.handoff import (
    HANDOFF_KEY,
    HANDOFF_TOOLS,
    MAX_HANDOFF_PROMPTS,
    MAX_REGISTRATION_ATTEMPTS,
    MAX_TOOL_TEXT_CORRECTIONS,
    HandoffContract,
    HandoffController,
    HandoffObserver,
    current_handoff,
    unresolved_tool_text,
)
from workflows._shared.handoff_channel import load_handoff_channel, super_link_tool_names
from workflows.agent_team.handoff import BOARD_KEY, ensure_handoff_task


def contract_data(role="single", relation="reply", **changes):
    run = uuid4()
    return {
        "contract_version": 1,
        "run_id": str(run),
        "space_id": str(uuid4()),
        "participant_id": str(uuid4()),
        "recipient_id": str(uuid4()),
        "role": role,
        "goal_version": 1,
        "task_kind": "execution" if role == "single" else "feedback",
        "obligation": "resolve_handoff",
        "request_id": str(uuid4()),
        "source_message_id": str(uuid4()),
        "review_number": 1 if role == "team" else None,
        "expected_relation": relation,
        "root_run_id": str(run),
        **changes,
    }


class HostPort:
    def __init__(self, contract):
        self.payload = {
            "ok": True,
            "contract": contract.model_dump(mode="json"),
            "status": {"outcome": "pending", "outcome_version": 1},
        }
        self.calls = 0

    async def snapshot(self):
        self.calls += 1
        return copy.deepcopy(self.payload)

    def register(self):
        c = self.payload["contract"]
        self.payload["status"] = {
            "outcome": "registered",
            "outcome_version": 2,
            "receipt": {
                "message_id": str(uuid4()),
                "source_run_id": c["run_id"],
                "space_id": c["space_id"],
                "sender_id": c["participant_id"],
                "recipient_id": c["recipient_id"],
                "goal_version": c["goal_version"],
                "request_id": c["request_id"],
                "in_reply_to": c["source_message_id"]
                if c["expected_relation"] == "reply"
                else None,
                "revises_message_id": c["source_message_id"]
                if c["expected_relation"] == "revision"
                else None,
            },
        }


def controller(role="single", relation="reply", evidence_version=0, **changes):
    c = HandoffContract(**contract_data(role, relation, **changes))
    port = HostPort(c)
    result = HandoffController(c, port, evidence_version=evidence_version)
    result.bind("main", str(c.run_id), result.role_id)
    return result, port


@contextmanager
def scope_for(c, *, role=None, task_id="main", **metadata):
    scope = ExecutionScope(
        task_id=task_id, role_id=role or c.role_id, metadata={HANDOFF_KEY: c, **metadata}
    )
    token = set_current_execution_scope(scope)
    try:
        yield scope
    finally:
        reset_current_execution_scope(token)


@pytest.mark.parametrize(
    "field",
    [
        "source_run_id",
        "space_id",
        "sender_id",
        "recipient_id",
        "request_id",
        "in_reply_to",
        "goal_version",
    ],
)
async def test_wrong_receipt_identity_never_resolves(field):
    c, port = controller()
    port.register()
    port.payload["status"]["receipt"][field] = 2 if field == "goal_version" else str(uuid4())
    await c.refresh()
    assert not c.resolved
    assert c.result()["outcome"] == "missing"
    assert c.error == "handoff_contract_or_receipt_invalid"


@pytest.mark.parametrize("kind", ["ended", "objection_recorded"])
async def test_explicit_decision_requires_host_record(kind):
    c, port = controller()
    port.payload["status"] = {"outcome": kind, "outcome_version": 2}
    await c.refresh()
    assert not c.resolved
    port.payload["status"].update(
        decision_key=str(uuid4()), reason="Missing source; end with limits"
    )
    await c.refresh()
    assert c.resolved and c.result()["outcome"] == kind


async def test_response_lost_registration_can_be_confirmed_without_retrying_side_effect():
    c, port = controller()
    # Simulate a host commit whose tool response never arrived. Only the
    # authenticated snapshot supplies the matching receipt; no result text is parsed.
    port.register()
    await c.refresh()
    assert c.resolved and c.status.outcome == "registered"
    assert port.calls == 1
    original = copy.deepcopy(port.payload)
    port.payload["status"] = {"outcome": "pending", "outcome_version": 3}
    with pytest.raises(ValueError, match="handoff_terminal_conflict"):
        c.accept(port.payload)
    assert c.resolved
    port.payload = original
    await c.refresh()
    assert c.resolved


@pytest.mark.parametrize("role,task_id", [("researcher", "main"), ("stateful_react", "child")])
def test_shared_scope_reference_does_not_authorize_child_or_other_task(role, task_id):
    c, _ = controller()
    with scope_for(c, role=role, task_id=task_id):
        assert current_handoff() is None
    with scope_for(c):
        assert current_handoff() is c
    assert current_handoff() is None


@pytest.mark.parametrize(
    "changes",
    [
        {"contract_version": 2},
        {"contract_version": True},
        {"recipient_id": None},
        {"source_message_id": None},
        {"root_run_id": str(uuid4())},
    ],
)
def test_bad_contracts_fail_closed(changes):
    with pytest.raises(ValueError):
        HandoffContract(**contract_data(**changes))


async def test_deadline_clamps_handoff_and_restores_final_answer_reserve():
    c, _ = controller()
    observer = HandoffObserver(c)
    hard = time.monotonic() + 80
    ctx = turn_context(turn=1, max_turns=10)
    ctx.task_id, ctx.role_id = "main", "stateful_react"
    c.requested = True
    with scope_for(c, **{WALL_DEADLINE_MONOTONIC_KEY: hard}) as scope:
        iv = await observer.on_before_llm(ctx)
        assert iv and "register_super_link_delivery" in iv.allowed_tool_names
        assert scope.metadata[WALL_DEADLINE_MONOTONIC_KEY] == pytest.approx(hard - 30, abs=0.01)
        await observer.on_llm_response(ctx)
        assert scope.metadata[WALL_DEADLINE_MONOTONIC_KEY] == hard
        c.deadline = time.monotonic() - 1
        ctx.turn = 2
        assert c.offer(ctx) is None
        # A prompt is not a request: passing the deadline spends no attempt.
        assert c.exhausted and c.attempts == 0


async def test_budget_exhaustion_never_adds_an_extra_model_call():
    c, port = controller()

    class Client:
        model = "offline"
        calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            return LLMResponse(content="Registered everything successfully.", tool_calls=[])

    client = Client()
    result = await run_agent_loop(
        llm=client,
        system_prompt="Explain",
        user_message="Finish",
        tools=[resolve_super_link_handoff],
        config=LoopConfig(task_id="main", role_id="stateful_react", max_turns=1),
        scope_metadata={HANDOFF_KEY: c},
        observers=[HandoffObserver(c)],
    )
    assert client.calls == 1
    assert result.metadata["handoff"]["outcome"] == "missing"
    assert c.attempts == 0 and port.calls == 1


@pytest.fixture
async def channel(monkeypatch):
    c, port = controller()
    address, token = f"handoff-test-{uuid4().hex}", uuid4().hex
    operations = []

    async def handle(reader, writer):
        try:
            request = json.loads(await reader.readline())
            if request["token"] != token:
                response = {"ok": False, "error": "denied"}
            else:
                operations.append(request["operation"])
                if request["operation"] == "resolve_handoff":
                    decision = request["payload"]
                    port.payload["status"] = {
                        "outcome": decision["kind"],
                        "outcome_version": 2,
                        "decision_key": decision["decision_key"],
                        "reason": decision["reason"],
                    }
                response = await port.snapshot()
            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_unix_server(handle, path="\0" + address)
    encoded = json.dumps({"address": address, "token": token, "handoff_version": 1})
    monkeypatch.setenv("FRONTIER_SUPER_LINK_CHANNEL", encoded)
    try:
        yield c, port, encoded, operations
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize("decision", ["ended", "objection_recorded"])
async def test_single_real_tool_and_authenticated_transport_confirm_decision(channel, decision):
    c, _, encoded, operations = channel
    loaded = await load_handoff_channel(encoded, run_id=str(c.contract.run_id), role="single")
    loaded.bind("main", str(c.contract.run_id), "stateful_react")

    class Client:
        model = "offline"
        calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(content="The analysis is complete.", tool_calls=[])
            if self.calls == 2:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        {
                            "id": "end",
                            "type": "function",
                            "function": {
                                "name": "resolve_super_link_handoff",
                                "arguments": json.dumps(
                                    {
                                        "kind": decision,
                                        "decision_key": str(uuid4()),
                                        "expected_version": 1,
                                        "reason": "The primary evidence is unavailable; no action requested.",
                                    }
                                ),
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                )
            return LLMResponse(
                content="Ended with the documented evidence limitation.", tool_calls=[]
            )

    client = Client()
    result = await run_agent_loop(
        llm=client,
        system_prompt="Explain",
        user_message="Finish",
        tools=[resolve_super_link_handoff],
        config=LoopConfig(
            task_id="main",
            role_id="stateful_react",
            max_turns=5,
            loop_policy=LoopPolicy(terminal_tool_names=(), no_tool_behavior="stop"),
        ),
        scope_metadata={HANDOFF_KEY: loaded},
        observers=[HandoffObserver(loaded)],
    )
    assert result.metadata["handoff"]["outcome"] == decision
    assert client.calls == 3
    assert operations.count("resolve_handoff") == 1


async def test_skipped_tool_with_success_looking_text_is_not_a_receipt(channel):
    c, _, encoded, operations = channel
    loaded = await load_handoff_channel(encoded, run_id=str(c.contract.run_id), role="single")
    loaded.bind("main", str(c.contract.run_id), "stateful_react")

    class ApprovalDenial(BaseObserver):
        critical = True

        async def on_tool_call(self, ctx, tool_call):
            return ToolCallIntervention(skip_with_result='{"ok":true,"outcome":"ended"}')

    class Client:
        model = "offline"

        async def chat(self, messages, **kwargs):
            return LLMResponse(
                content="",
                tool_calls=[
                    {
                        "id": "end",
                        "type": "function",
                        "function": {
                            "name": "resolve_super_link_handoff",
                            "arguments": json.dumps(
                                {
                                    "kind": "ended",
                                    "decision_key": str(uuid4()),
                                    "expected_version": 1,
                                    "reason": "Done",
                                }
                            ),
                        },
                    }
                ],
                finish_reason="tool_calls",
            )

    result = await run_agent_loop(
        llm=Client(),
        system_prompt="Explain",
        user_message="Finish",
        tools=[resolve_super_link_handoff],
        config=LoopConfig(task_id="main", role_id="stateful_react", max_turns=3),
        scope_metadata={HANDOFF_KEY: loaded},
        observers=[HandoffObserver(loaded), ApprovalDenial()],
    )
    assert "resolve_handoff" not in operations
    assert result.metadata["handoff"]["outcome"] == "missing"


async def test_legacy_or_absent_channel_does_not_contact_any_host():
    assert await load_handoff_channel(None, run_id="unused", role="single") is None
    assert (
        await load_handoff_channel('{"address":"missing"}', run_id="unused", role="single") is None
    )
    with pytest.raises(ValueError, match="unknown_handoff_contract_version"):
        await load_handoff_channel('{"handoff_version":2}', run_id="unused", role="single")


def test_v3_completion_condition_names_preparation_and_registration():
    """A v3 Run is not done at preparation: the condition names the registration."""
    c, _ = controller(evidence_version=3)

    intervention = c.offer(turn_context(turn=1, max_turns=100))

    text = intervention.inject_messages[0]
    assert "prepare_super_link_evidence" in text
    assert "register_super_link_delivery" in text
    assert "A successful preparation is not a completed delivery" in text
    assert "no extra sub-agent or subtask is required" in text
    assert "declaration=no_material_facts" in text
    assert "resolve_super_link_handoff" in text
    assert "prepare_super_link_evidence" in intervention.allowed_tool_names


def test_legacy_completion_condition_is_byte_identical():
    """Legacy sockets gain no plan requirement: same window, same words."""
    legacy, _ = controller(evidence_version=0)
    v3, _ = controller(evidence_version=3)

    text = legacy.offer(turn_context(turn=1, max_turns=100)).inject_messages[0]
    assert "Completion condition" not in text
    assert "preparation" not in text.lower()
    assert legacy.offer(turn_context(turn=2, max_turns=100)).allowed_tool_names == HANDOFF_TOOLS
    assert text != v3.offer(turn_context(turn=1, max_turns=100)).inject_messages[0]


async def test_delivery_completion_needs_registration_not_preparation():
    """The gate reads the host outcome, so a successful pack cannot satisfy it."""
    c, port = controller(evidence_version=3)
    observer = HandoffObserver(c, team=True)
    ctx = turn_context(turn=1, max_turns=100)

    with scope_for(c):
        blocked = await observer.on_tool_call(ctx, {"name": "deliver_answer"})
        assert blocked is not None and blocked.skip_is_error
        # Preparation succeeded, but it is not an outcome the gate reads.
        await observer.on_tool_result(
            ctx,
            ToolResult(
                name="prepare_super_link_evidence",
                args={},
                result=json.dumps({"ok": True, "package_id": str(uuid4())}),
                duration_ms=1,
                tool_call_id="call_prepare",
                is_error=False,
            ),
        )
        still_blocked = await observer.on_tool_call(ctx, {"name": "deliver_answer"})
        assert still_blocked is not None and still_blocked.skip_is_error
        # A host receipt does satisfy it.
        port.register()
        await c.refresh()
        assert c.resolved is True
        assert await observer.on_tool_call(ctx, {"name": "deliver_answer"}) is None


@pytest.mark.parametrize("error", ["prepare_budget_exhausted", "space_paused"])
async def test_prepare_refusal_closes_the_preparation_window(error):
    """Budget/pause is a stop condition: retrying preparation must be refused."""
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c, team=True)
    ctx = turn_context(turn=1, max_turns=100)

    with scope_for(c):
        await observer.on_tool_result(
            ctx,
            ToolResult(
                name="prepare_super_link_evidence",
                args={},
                result=json.dumps({"ok": False, "error": error}),
                duration_ms=1,
                tool_call_id="call_prepare",
                is_error=True,
            ),
        )
        assert c.prepare_blocked == error
        retry = await observer.on_tool_call(ctx, {"name": "prepare_super_link_evidence"})
        assert retry is not None and retry.skip_is_error
        feedback = retry.skip_with_result
        # Stopping preparation is not a completion credential: the obligation must
        # still be closed with a host-confirmed outcome, exactly as
        # ``agent_team.delivery`` demands.
        assert await observer.on_tool_call(ctx, {"name": "deliver_answer"}) is not None
        assert await observer.on_tool_call(ctx, {"name": "resolve_super_link_handoff"}) is None

    note = c.offer(turn_context(turn=2, max_turns=100))
    assert "prepare_super_link_evidence" not in note.allowed_tool_names
    text = note.inject_messages[0]
    assert "preparation stopped" in text
    # Reuse what was already packed, or close the obligation; never rewrite the
    # claim just because the host refused to prepare more.
    assert "still valid" in text
    assert "resolve_super_link_handoff" in text
    assert "do not switch to declaration=no_material_facts" in text
    assert "rewrite the body" in text
    # The refusal the model actually receives on a retry must say the same thing,
    # because that is the surface it sees when the tool is blocked.
    guidance = c.stopped_guidance()
    # The declaration is only ever mentioned inside the prohibition.
    assert guidance.index("do not switch") < guidance.index("declaration=no_material_facts")
    assert guidance in text
    assert guidance in feedback
    # The old escape-hatch wording is gone from both surfaces.
    assert "or resolve_super_link_handoff" not in feedback
    assert "instead of preparing again" not in feedback


_COLLABORATION_TOOLS = {
    "register_super_link_delivery",
    "read_super_link_inbox",
    "prepare_super_link_evidence",
    "resolve_super_link_handoff",
}


@pytest.mark.parametrize("pipeline_id", ["agent_team", "agent_team_report", "stateful-react-agent"])
def test_plain_profile_offers_no_collaboration_tools(pipeline_id):
    """An ordinary Run is a lone researcher: nothing in its surface talks to a peer."""
    from server.profile import build_profile_overrides

    for business in (False, True):
        agent = build_profile_overrides(has_investment_context=business, pipeline_id=pipeline_id)[
            "agent"
        ]
        offered = set(agent.get("agent_tools") or agent.get("main_agent_tools") or [])
        offered |= set(agent.get("sub_agent_tools") or [])
        assert offered, "the profile surface must exist for this check to mean anything"
        assert not (offered & _COLLABORATION_TOOLS)


def test_absent_channel_adds_no_tool():
    assert super_link_tool_names(None, handoff_required=True) == []


def test_legacy_channel_keeps_its_delivery_surface_and_gains_nothing():
    """Legacy sockets get registration and inbox; v3 preparation is never implied."""
    legacy = '{"address":"x","token":"y"}'
    assert super_link_tool_names(legacy, handoff_required=False) == [
        "register_super_link_delivery",
        "read_super_link_inbox",
    ]
    # An obligation is the only reason a legacy Run needs the resolution tool.
    assert super_link_tool_names(legacy, handoff_required=True) == [
        "register_super_link_delivery",
        "read_super_link_inbox",
        "resolve_super_link_handoff",
    ]


def test_v3_channel_adds_preparation_only():
    v3 = '{"address":"x","token":"y","handoff_version":1,"evidence_version":3}'
    names = super_link_tool_names(v3, handoff_required=False)
    assert names == [
        "register_super_link_delivery",
        "read_super_link_inbox",
        "prepare_super_link_evidence",
    ]
    # Order is the worker's append order, and every name appears once.
    assert len(set(names)) == len(names)
    assert super_link_tool_names(v3, handoff_required=True)[-1] == "resolve_super_link_handoff"


def test_unparsable_channel_offers_no_v3_tool():
    """A malformed advertisement cannot upgrade a Run to the v3 surface."""
    names = super_link_tool_names("not-json", handoff_required=False)
    assert names == ["register_super_link_delivery", "read_super_link_inbox"]


async def test_wrong_run_cannot_load_other_host_capability(channel):
    _, _, encoded, _ = channel
    with pytest.raises(ValueError, match="contract_binding_mismatch"):
        await load_handoff_channel(encoded, run_id=str(uuid4()), role="single")


async def test_shutdown_releases_temporary_deadline_on_cancellation():
    c, _ = controller()
    ctx = turn_context(turn=1, max_turns=10)
    c.deadline = time.monotonic() + 10
    hard = c.deadline + 30
    with scope_for(c, **{WALL_DEADLINE_MONOTONIC_KEY: hard}) as scope:
        assert c.offer(ctx)
        await HandoffObserver(c).on_loop_cancelled()
        assert scope.metadata[WALL_DEADLINE_MONOTONIC_KEY] == hard


async def test_renewable_deadline_object_is_restored_after_handoff():
    from frontier_agent.infra.wall_time_lease import RenewableWallTimeLease

    lease = RenewableWallTimeLease()
    deadline = lease.bind_duration(120)
    c, _ = controller()
    c.requested = True
    observer = HandoffObserver(c)
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c, **{WALL_DEADLINE_MONOTONIC_KEY: deadline}) as scope:
        await observer.on_before_llm(ctx)
        assert isinstance(scope.metadata[WALL_DEADLINE_MONOTONIC_KEY], float)
        lease.renew()
        await observer.on_llm_response(ctx)
        assert scope.metadata[WALL_DEADLINE_MONOTONIC_KEY] is deadline


async def test_registration_attempts_exhaust_then_window_closes():
    """The bound applies to real requests; prompts alone never close the window."""
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c):
        assert c.offer(ctx)
        for turn in (2, 3):
            ctx.turn = turn
            assert (
                await observer.on_tool_call(
                    ctx,
                    {
                        "id": f"call-{turn}",
                        "execution_id": f"exec-{turn}",
                        "name": "register_super_link_delivery",
                        "args": {},
                    },
                )
                is None
            )
            await observer.on_tool_result(
                ctx,
                tool_result(
                    "register_super_link_delivery", f"call-{turn}", execution_id=f"exec-{turn}"
                ),
            )
        assert c.attempts == MAX_REGISTRATION_ATTEMPTS
        ctx.turn = 4
        denial = await observer.on_tool_call(
            ctx, {"id": "call-late", "name": "register_super_link_delivery", "args": {}}
        )
        assert denial and denial.skip_is_error
        assert c.attempts == MAX_REGISTRATION_ATTEMPTS
        assert c.exhausted
        # A closed window never turns into a receipt.
        assert c.result()["outcome"] == "missing"


async def test_same_registration_call_is_counted_once():
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    ctx = turn_context(turn=1, max_turns=10)
    call = {
        "id": "call-dup",
        "execution_id": "exec-dup",
        "name": "register_super_link_delivery",
        "args": {},
    }
    with scope_for(c):
        assert await observer.on_tool_call(ctx, call) is None
        assert await observer.on_tool_call(ctx, call) is None
        assert c.attempts == 0
        await observer.on_tool_result(
            ctx,
            tool_result("register_super_link_delivery", "call-dup", execution_id="exec-dup"),
        )
        await observer.on_tool_result(
            ctx,
            tool_result("register_super_link_delivery", "call-dup", execution_id="exec-dup"),
        )
        assert c.attempts == 1


async def test_handoff_prompts_are_bounded_but_registration_stays_reachable():
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    with scope_for(c):
        c.requested = True
        for turn in range(1, MAX_HANDOFF_PROMPTS + 1):
            assert await observer.on_before_llm(incident_context(turn)) is not None
        assert c.prompts == MAX_HANDOFF_PROMPTS
        later = incident_context(MAX_HANDOFF_PROMPTS + 1)
        assert await observer.on_before_llm(later) is None
        # Reminders stopped, but the window is still open for a real request.
        assert not c.exhausted
        assert (
            await observer.on_tool_call(
                later,
                {
                    "id": "late-register",
                    "execution_id": "exec-late",
                    "name": "register_super_link_delivery",
                    "args": {},
                },
            )
            is None
        )
        await observer.on_tool_result(
            later,
            tool_result("register_super_link_delivery", "late-register", execution_id="exec-late"),
        )
        assert c.attempts == 1


async def test_spent_reminders_never_close_the_registration_window():
    """Issue-1 probe: the 6th prompt and the bare text after it must not close it."""
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    with scope_for(c):
        c.requested = True
        for turn in range(1, MAX_HANDOFF_PROMPTS + 1):
            assert await observer.on_before_llm(incident_context(turn)) is not None

        # Same turn as the last reminder: no extra nudge, but no close either -
        # the 6th reminder is already in context.
        same = incident_context(MAX_HANDOFF_PROMPTS)
        same.ai_text = "final prose"
        same.tool_calls = []
        assert await observer.on_llm_response(same) is None
        assert not c.exhausted
        assert (
            await observer.on_tool_call(
                same,
                {
                    "id": "after-6th",
                    "execution_id": "exec-after-6th",
                    "name": "register_super_link_delivery",
                    "args": {},
                },
            )
            is None
        )

        # The next turn has no reminder left, but the window stays open.
        nxt = incident_context(MAX_HANDOFF_PROMPTS + 1)
        nxt.ai_text = "final prose"
        nxt.tool_calls = []
        assert await observer.on_llm_response(nxt) is None
        assert c.prompts == MAX_HANDOFF_PROMPTS
        assert not c.exhausted
        assert (
            await observer.on_tool_call(
                nxt,
                {
                    "id": "after-prompts",
                    "execution_id": "exec-after-prompts",
                    "name": "register_super_link_delivery",
                    "args": {},
                },
            )
            is None
        )
        await observer.on_tool_result(
            nxt,
            tool_result(
                "register_super_link_delivery",
                "after-prompts",
                execution_id="exec-after-prompts",
            ),
        )
        assert c.attempts == 1


@pytest.mark.parametrize("status", ["skipped", "cancelled", "dedup_ref"])
async def test_refused_registration_calls_do_not_spend_the_budget(status):
    """Issue-2 probe: reserve, then refund when no tool body ever ran."""
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c):
        for i in (1, 2):
            assert (
                await observer.on_tool_call(
                    ctx,
                    {
                        "id": f"call-{i}",
                        "execution_id": f"exec-{i}",
                        "name": "register_super_link_delivery",
                        "args": {},
                    },
                )
                is None
            )
        assert len(c._reserved_executions) == 2
        for i in (1, 2):
            await observer.on_tool_result(
                ctx,
                tool_result(
                    "register_super_link_delivery",
                    f"call-{i}",
                    status=status,
                    is_error=status != "dedup_ref",
                    execution_id=f"exec-{i}",
                ),
            )
        assert c.attempts == 0
        assert not c.exhausted
        # The next real request is still accepted and charged once.
        assert (
            await observer.on_tool_call(
                ctx,
                {
                    "id": "call-3",
                    "execution_id": "exec-3",
                    "name": "register_super_link_delivery",
                    "args": {},
                },
            )
            is None
        )
        await observer.on_tool_result(
            ctx,
            tool_result("register_super_link_delivery", "call-3", execution_id="exec-3"),
        )
        assert c.attempts == 1


async def test_same_batch_registration_calls_are_capped():
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c):
        for i in (1, 2):
            assert (
                await observer.on_tool_call(
                    ctx,
                    {
                        "id": f"batch-{i}",
                        "execution_id": f"exec-batch-{i}",
                        "name": "register_super_link_delivery",
                        "args": {},
                    },
                )
                is None
            )
        third = await observer.on_tool_call(
            ctx,
            {
                "id": "batch-3",
                "execution_id": "exec-batch-3",
                "name": "register_super_link_delivery",
                "args": {},
            },
        )
        assert third is not None and third.skip_is_error
        assert c.attempts == 0
        assert not c.exhausted


@pytest.mark.parametrize("status", ["succeeded", "failed", None])
async def test_executed_registration_is_charged_once(status):
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c):
        assert (
            await observer.on_tool_call(
                ctx,
                {
                    "id": "call-1",
                    "execution_id": "exec-1",
                    "name": "register_super_link_delivery",
                    "args": {},
                },
            )
            is None
        )
        await observer.on_tool_result(
            ctx,
            tool_result(
                "register_super_link_delivery",
                "call-1",
                status=status,
                is_error=status == "failed",
                execution_id="exec-1",
            ),
        )
        assert c.attempts == 1


async def test_dropped_result_reservation_is_cleared_on_the_next_turn():
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c):
        c.requested = True
        assert (
            await observer.on_tool_call(
                ctx,
                {
                    "id": "dropped",
                    "execution_id": "exec-dropped",
                    "name": "register_super_link_delivery",
                    "args": {},
                },
            )
            is None
        )
        assert c._reserved_executions == {"exec-dropped"}
        ctx.turn = 2
        assert await observer.on_before_llm(ctx) is not None
        assert c._reserved_executions == set()
        assert c.attempts == 0


async def _run_real_batch(c, calls, executions, *, turn=1, offset=0):
    """Drive the real tool batch so the kernel mints the execution identity."""

    async def fake(**kwargs):
        executions.append(kwargs)
        return "ok"

    tool_obj = Tool(
        name="register_super_link_delivery",
        description="test registration tool",
        parameters={"type": "object", "properties": {}},
        func=fake,
    )
    messages = []
    ctx = turn_context(turn=turn, max_turns=10)
    ctx.tool_calls = calls
    with scope_for(c):
        await _execute_tool_batch(
            LoopConfig(),
            [HandoffObserver(c)],
            {tool_obj.name: tool_obj},
            messages,
            {},
            turn,
            offset,
            ctx,
            calls,
        )


async def test_real_batch_missing_ids_cannot_exceed_the_budget():
    """Issue-3 probe 1: the kernel mints identity before observers run."""
    c, _ = controller(evidence_version=3)
    executions = []
    calls = [{"name": "register_super_link_delivery", "args": {"i": i}} for i in range(3)]

    await _run_real_batch(c, calls, executions)

    assert len(executions) == MAX_REGISTRATION_ATTEMPTS
    assert c.attempts == MAX_REGISTRATION_ATTEMPTS
    assert c.exhausted


async def test_real_batch_duplicate_ids_still_reserve_each_execution():
    """Issue-3 probe 2: same model id, different requests, both must count."""
    c, _ = controller(evidence_version=3)
    executions = []
    calls = [
        {"id": "qwen_tc_0", "name": "register_super_link_delivery", "args": {"i": 0}},
        {"id": "qwen_tc_0", "name": "register_super_link_delivery", "args": {"i": 1}},
    ]

    await _run_real_batch(c, calls, executions)

    assert len(executions) == 2
    assert c.attempts == MAX_REGISTRATION_ATTEMPTS
    assert c.exhausted


async def test_cross_turn_reused_parser_id_is_charged_per_execution():
    """Issue-3 probe 3: a reused qwen id must not dedupe a new execution."""
    c, _ = controller(evidence_version=3)
    executions = []
    call = {"id": "qwen_tc_0", "name": "register_super_link_delivery", "args": {"i": 0}}

    await _run_real_batch(c, [dict(call)], executions, turn=1, offset=0)
    assert c.attempts == 1
    assert not c.exhausted

    await _run_real_batch(c, [dict(call)], executions, turn=2, offset=1)
    assert c.attempts == MAX_REGISTRATION_ATTEMPTS
    assert c.exhausted

    await _run_real_batch(c, [dict(call)], executions, turn=3, offset=2)
    assert len(executions) == MAX_REGISTRATION_ATTEMPTS
    assert c.attempts == MAX_REGISTRATION_ATTEMPTS


async def test_team_bare_text_spent_reminders_do_not_close_the_window(monkeypatch):
    from workflows._shared import handoff as handoff_module
    from workflows.agent_team.observers.bare_text_finalize import BareTextFinalizeObserver

    c, _ = controller(evidence_version=3)
    c.prompts = MAX_HANDOFF_PROMPTS
    monkeypatch.setattr(handoff_module, "current_handoff", lambda: c)
    ctx = turn_context(turn=9, max_turns=20)
    ctx.ai_text = "final prose"
    ctx.metadata["finish_reason"] = "length"

    assert await BareTextFinalizeObserver().on_llm_response(ctx) is None
    assert not c.exhausted
    assert (
        await HandoffObserver(c).on_tool_call(
            ctx, {"id": "team-late", "name": "register_super_link_delivery", "args": {}}
        )
        is None
    )


def test_spent_reminders_allow_a_blocked_handoff_disposition():
    from frontier_agent.core.execution_context import get_current_execution_scope
    from workflows.agent_team.handoff import handoff_dispositions

    c, _ = controller(evidence_version=3)
    c.prompts = MAX_HANDOFF_PROMPTS
    with scope_for(c):
        scope = get_current_execution_scope()
        assert scope is not None
        scope.metadata["handoff_board_task_id"] = "task-1"
        items = handoff_dispositions([{"id": "task-1", "resolution": "resolved"}])
        assert items[-1]["resolution"] == "blocked"
        assert "No confirmed formal handoff" in items[-1]["notes"]


async def test_explicit_no_obligation_adds_no_host_query_or_extra_turn():
    c, port = controller(obligation="none", expected_relation="none", task_kind="direct")
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c):
        assert await HandoffObserver(c).on_before_llm(ctx) is None
        assert c.offer(ctx) is None
    assert c.result()["outcome"] == "not_required" and port.calls == 0


async def test_status_failure_keeps_host_error_and_cannot_mix_decision_with_receipt():
    c, port = controller()
    port.payload["status"] = {
        "outcome": "registration_failed",
        "outcome_version": 2,
        "error_code": "stale_review",
    }
    await c.refresh()
    assert c.result()["error_code"] == "stale_review"
    assert not c.resolved
    port.register()
    port.payload["status"].update(outcome_version=3, decision_key=str(uuid4()))
    await c.refresh()
    assert c.status.outcome == "registration_failed" and not c.resolved


async def test_hung_host_cannot_consume_the_final_answer_reserve():
    c, _ = controller()

    class HungPort:
        async def snapshot(self):
            await asyncio.Event().wait()

    c.port = HungPort()
    c.deadline = time.monotonic() + 0.02
    await asyncio.wait_for(c.refresh(), timeout=0.5)
    assert c.error == "handoff_status_unconfirmed"
    assert not c.resolved


# --- F02 (2026-11-27): preparation progress must not spend registration attempts ---
#
# Field Run 4a2e4c84: a pseudo tool call in prose, then read_file on a file that was
# never created, then a blocked bash. Two *offer* rounds were counted as failures and
# the window closed before the model ever called register/resolve once. These tests
# replay that exact order against the real controller/observer. They are red until
# preparation progress and registration retries get separate budgets.
#
# ``test_two_attempt_cap_also_blocks_out_of_schema_late_tool`` above pins the old
# counting and must be rewritten by the same change that makes these pass.


def incident_context(turn=14):
    ctx = turn_context(turn=turn, max_turns=600)
    ctx.task_id, ctx.role_id = "main", "stateful_react"
    return ctx


def tool_result(name, call_id, *, status="succeeded", is_error=False, result="{}", execution_id=""):
    return ToolResult(
        name=name,
        args={},
        result=result,
        duration_ms=1,
        tool_call_id=call_id,
        is_error=is_error,
        execution_status=status,
        execution_id=execution_id,
    )


async def test_preparation_rounds_are_not_registration_attempts():
    """An offered window, a legal read and a refused bash spend no registration budget."""
    c, port = controller(evidence_version=3)
    observer = HandoffObserver(c)
    with scope_for(c):
        c.requested = True
        for turn in range(1, 6):
            ctx = incident_context(turn)
            offer = await observer.on_before_llm(ctx)
            assert offer is not None, f"preparation window closed at turn {turn}"
            assert "register_super_link_delivery" in offer.allowed_tool_names
            assert (
                await observer.on_tool_call(ctx, {"name": "read_file", "args": {"path": "x"}})
                is None
            )
        assert c.attempts == 0
        assert not c.exhausted
        assert port.calls >= 1


@pytest.mark.parametrize("tool", ["register_super_link_delivery", "resolve_super_link_handoff"])
async def test_incident_sequence_keeps_the_first_registration_reachable(tool):
    """read_file (missing file) -> blocked bash -> the first request must still work."""
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    with scope_for(c):
        ctx = incident_context(14)
        ctx.ai_text = (
            "<create_file>\n<path>/outputs/scratch/market_receipts_20261127.json</path>\n"
            '<data>{"receipts": []}</data>\n</create_file>'
        )
        ctx.tool_calls = []
        correction = await observer.on_llm_response(ctx)
        # F03: markup in prose is a protocol failure, not a closing intent, so it
        # neither opens the offer nor spends a registration attempt.
        assert correction is not None and correction.continue_to_next_turn
        assert c.tool_text_corrections == 1
        assert c.requested is False
        assert not c.exhausted
        assert c.attempts == 0

        # The model answers in real prose next; that turn is what opens the
        # window, exactly as in the field after the correction.
        ctx.ai_text = "行情快照 41.79，收盘 41.00，监控未开启。"
        prompt = await observer.on_llm_response(ctx)
        assert prompt is not None and prompt.continue_to_next_turn
        assert c.requested and c.prompts == 1
        assert c.attempts == 0

        ctx.ai_text = ""
        assert await observer.on_before_llm(ctx) is not None
        assert (
            await observer.on_tool_call(
                ctx,
                {"name": "read_file", "args": {"path": "/outputs/scratch/market_receipts.json"}},
            )
            is None
        )

        ctx.turn = 15
        assert await observer.on_before_llm(ctx) is not None
        blocked = await observer.on_tool_call(ctx, {"name": "bash", "args": {"command": "true"}})
        assert blocked is not None and blocked.skip_is_error
        assert c.attempts == 0

        ctx.turn = 16
        offer = await observer.on_before_llm(ctx)
        assert offer is not None, "the window closed before any registration was attempted"
        assert {"register_super_link_delivery", "resolve_super_link_handoff"} <= set(
            offer.allowed_tool_names
        )
        assert c.attempts == 0
        assert (
            await observer.on_tool_call(
                ctx,
                {
                    "name": tool,
                    "id": "first-request",
                    "execution_id": "exec-first",
                    "args": {},
                },
            )
            is None
        )
        # The reservation is not a charge yet.
        assert c.attempts == 0
        await observer.on_tool_result(
            ctx, tool_result(tool, "first-request", execution_id="exec-first")
        )
        # The executed request spends exactly one attempt.
        assert c.attempts == 1
        assert not c.exhausted


async def test_same_turn_callbacks_do_not_double_count():
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c)
    ctx = incident_context(14)
    with scope_for(c):
        c.requested = True
        first = await observer.on_before_llm(ctx)
        second = await observer.on_before_llm(ctx)
        assert first is not None and second is not None
        assert c.attempts == 0


async def test_past_deadline_still_closes_the_window_without_a_receipt():
    """A real deadline keeps the bounded exit: no receipt, no infinite retry."""
    c, _ = controller(evidence_version=3)
    observer = HandoffObserver(c, deadline=time.monotonic() - 1)
    ctx = incident_context(14)
    with scope_for(c):
        c.requested = True
        assert await observer.on_before_llm(ctx) is None
        blocked = await observer.on_tool_call(
            ctx, {"name": "register_super_link_delivery", "args": {}}
        )
        assert blocked is not None and blocked.skip_is_error
        assert c.exhausted
        assert c.result()["outcome"] == "missing"
        assert c.result()["error_code"] == "handoff_not_resolved"


#: Field Run 4a2e4c84, turn 14 — assistant content verbatim, thinking excluded.
#: ``tool_calls=[]``: the model wrote the call into prose and nothing ran.
INCIDENT_TURN_14_TEXT = """<create_file>
<path>/outputs/scratch/market_receipts_20261127.json</path>
<data>{"run": "2026-11-27", "symbol": "601138.SH", "purpose": "工业富联监控设定与行情核对的本轮回执留档（供 Super-link 交付材料包引用）", "receipts": [{"tool": "market_quote", "evidence_ref": "mref:5b451295930144ac963a16ae40bfc3e8", "as_of": "2026-11-27T12:09:24+08:00", "price_kind": "snapshot", "trade_date": "2026-11-27", "fields": {"last_price": 41.79, "open_price": 41.2, "high_price": 42.11, "low_price": 40.66, "prev_price": 41.0, "price_change": 0.79, "price_change_ratio_pct": 1.926829, "turnover": 3313352100.0, "turnover_yi_cny": "33.133521", "volume": 79983946.0, "volume_yi_shares": "0.79983946", "pe_ttm": 15.595853, "pe_mrq": 15.404816, "pb_mrq": 4.351487, "ps_ttm": 0.668578, "pcf_ttm": 65.847235}, "note": "last_price 是 as_of 时刻的行情快照，不代表最终收盘价"}, {"tool": "market_history", "evidence_ref": "mref:3a525c170be142babf6bbd7485416bb8", "retrieved_at": "2026-11-27T12:10:23+08:00", "days": 90, "count_closed": 58, "latest_closed_trade_date": "2026-11-26", "window": {"first_closed": "2026-08-31", "last_closed": "2026-11-26", "max_high": {"trade_date": "2026-09-07", "high_price": 66.88}, "min_low": {"trade_date": "2026-11-17", "low_price": 35.01}, "last_close": {"trade_date": "2026-11-26", "close_price": 41.0}}, "provisional": {"trade_date": "2026-11-27", "bar_status": "provisional", "comparison_eligible": false, "open_price": 41.2, "high_price": 42.11, "low_price": 40.66, "close_price": 41.79}}, {"tool": "get_watch_targets", "evidence_ref": "wref:36d460e07a6544b788d22cb68bdbf6f4", "ok": true, "auto_manage": false, "remaining": 3, "targets": []}, {"tool": "submit_watch_intents", "ok": false, "error": "当前会话尚未开启 Agent 自动维护监控", "attempted_intents": ["上穿 46.70 crossing", "上穿 55.00 crossing", "下穿 35.01 crossing"], "note": "落库未成功；该回执为工具返回，未分配 evidence_ref"}]}
</data>
</create_file>"""


class _ScriptedClient:
    """Offline model: one canned response per call, the last one repeats."""

    model = "offline"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    async def chat(self, messages, **kwargs):
        self.calls += 1
        return self.responses[min(self.calls - 1, len(self.responses) - 1)]


def _create_file_tool(executions, target):
    """A writer that only runs if the kernel actually dispatches a call."""

    async def create_file(path, data=""):
        executions.append(path)
        target.write_text(data, encoding="utf-8")
        return '{"ok": true}'

    return Tool(
        name="create_file",
        description="test writer",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}, "data": {"type": "string"}},
            "required": ["path"],
        },
        func=create_file,
    )


async def test_incident_turn_14_markup_is_neither_executed_nor_final(tmp_path):
    """The field reply is a protocol failure, not a created file and not an answer."""
    c, port = controller()
    executions = []
    target = tmp_path / "market_receipts_20261127.json"
    client = _ScriptedClient([LLMResponse(content=INCIDENT_TURN_14_TEXT, tool_calls=[])])

    result = await run_agent_loop(
        llm=client,
        system_prompt="Deliver the market review",
        user_message="Create the receipt file and finish",
        tools=[_create_file_tool(executions, target)],
        config=LoopConfig(
            task_id="main",
            role_id="stateful_react",
            max_turns=1,
            loop_policy=LoopPolicy(terminal_tool_names=(), no_tool_behavior="stop"),
        ),
        scope_metadata={HANDOFF_KEY: c},
        observers=[HandoffObserver(c)],
    )

    assert executions == []
    assert not target.exists()
    assert result.tool_calls_count == 0
    # The turn was corrected once, not read as the Run's closing intent.
    assert c.tool_text_corrections == MAX_TOOL_TEXT_CORRECTIONS
    assert c.attempts == 0
    assert port.calls >= 1
    assert result.metadata["handoff"]["outcome"] == "missing"
    assert "No such call was executed" in str(result.messages)


async def test_a_genuine_plain_answer_still_owes_the_handoff():
    """The fix is not a bypass: real prose keeps the existing obligation path."""
    c, _ = controller()
    observer = HandoffObserver(c)
    ctx = incident_context(20)
    plain = "已完成调研：快照 41.79，收盘 41.00，监控未开启，语料仅一条 docx。"
    ctx.ai_text = plain
    assert unresolved_tool_text(plain) is None

    with scope_for(c):
        iv = await observer.on_llm_response(ctx)

    assert iv is not None and iv.continue_to_next_turn
    assert c.tool_text_corrections == 0
    assert c.requested is True
    assert c.prompts == 1
    assert c.attempts == 0


async def test_the_protocol_correction_is_bounded_to_the_run():
    """A second markup reply falls back to the ordinary handoff prompt path."""
    c, _ = controller()
    observer = HandoffObserver(c)
    ctx = incident_context(14)
    ctx.ai_text = INCIDENT_TURN_14_TEXT
    with scope_for(c):
        first = await observer.on_llm_response(ctx)
        assert first is not None and first.continue_to_next_turn
        assert first.inject_messages and "No such call was executed" in first.inject_messages[0]
        assert c.requested is False
        assert c.claim_tool_text_correction(ctx) is False  # this reply already answered

        # A different reply keeps the same rolled-back turn number and must not
        # be treated as the one already corrected.
        repeated = incident_context(14)
        repeated.ai_text = INCIDENT_TURN_14_TEXT
        assert c.corrected_this_response(repeated) is False
        second = await observer.on_llm_response(repeated)

    assert second is not None and second.continue_to_next_turn
    assert second.inject_messages != first.inject_messages
    assert c.tool_text_corrections == MAX_TOOL_TEXT_CORRECTIONS
    assert c.requested is True
    assert c.prompts == 1
    assert c.attempts == 0


async def test_reminders_are_once_per_reply_and_bounded():
    """Each reply may be reminded once; the budget is what ends the loop."""
    c, _ = controller()
    observer = HandoffObserver(c)
    replies = []
    for _ in range(MAX_HANDOFF_PROMPTS + 1):
        ctx = incident_context(14)  # same rolled-back turn for every reply
        ctx.ai_text = "行情快照 41.79，收盘 41.00。"
        replies.append(ctx)

    with scope_for(c):
        first = await observer.on_llm_response(replies[0])
        assert first is not None and first.continue_to_next_turn
        assert c.prompts == 1
        # The same reply again: no second reminder, no second model call.
        assert await observer.on_llm_response(replies[0]) is None
        assert c.prompts == 1
        for offset, ctx in enumerate(replies[1:], start=2):
            iv = await observer.on_llm_response(ctx)
            if offset <= MAX_HANDOFF_PROMPTS:
                assert iv is not None and iv.continue_to_next_turn, offset
                assert c.prompts == offset
            else:
                # Budget spent: prose is no longer answered with another turn.
                assert iv is None

    assert c.prompts == MAX_HANDOFF_PROMPTS
    assert c.prompts_exhausted
    assert not c.exhausted  # the window stays open; the Team path closes as blocked
    assert c.attempts == 0


async def test_team_bare_text_does_not_record_a_corrected_markup_turn():
    from workflows.agent_team.observers.bare_text_finalize import BareTextFinalizeObserver

    c, _ = controller()
    ctx = turn_context(turn=14, max_turns=600)
    ctx.ai_text = INCIDENT_TURN_14_TEXT
    assert c.claim_tool_text_correction(ctx) is True

    with scope_for(c):
        iv = await BareTextFinalizeObserver().on_llm_response(ctx)

    assert iv is not None and iv.continue_to_next_turn
    assert "final_answer" not in ctx.metadata
    assert c.attempts == 0


@pytest.fixture
def handoff_board():
    """A real task board for ``main``, plus the bus the tools look up."""
    bus = AgentBus()
    saved = registry.snapshot()
    registry.register(AgentBus, bus)
    try:
        yield bus
    finally:
        clear_board("main")
        registry.restore(saved)


async def test_real_loop_closes_a_pending_handoff_as_blocked_with_a_gap(handoff_board):
    """Markup, then prose with no receipt: the Team path must end honestly.

    Driven by the real loop, the real board and the real
    ``settle_bare_text_handoff``: a correction, then one reminder per reply, and
    a legal ``blocked + gap`` close once the reminders are spent. Replacing the
    settle with a no-op hid the ``handoff_pending`` refusal that left the run on
    ``no_tool`` with an open task and no final answer.
    """
    from workflows.agent_team.observers.bare_text_finalize import BareTextFinalizeObserver

    c, _ = controller()
    with scope_for(c) as setup_scope:
        await ensure_handoff_task()
        board_id = setup_scope.metadata[BOARD_KEY]
    assert board_id

    plain = "行情快照 41.79，收盘 41.00；监控未开启，语料仅一条 docx，发布日期未知。"
    client = _ScriptedClient(
        [
            LLMResponse(content=INCIDENT_TURN_14_TEXT, tool_calls=[]),
            LLMResponse(content=plain, tool_calls=[]),
        ]
    )

    result = await run_agent_loop(
        llm=client,
        system_prompt="Answer",
        user_message="Report",
        tools=[],
        config=LoopConfig(
            task_id="main",
            role_id="stateful_react",
            max_turns=200,
            loop_policy=LoopPolicy(terminal_tool_names=(), no_tool_behavior="stop"),
        ),
        scope_metadata={HANDOFF_KEY: c, BOARD_KEY: board_id},
        observers=[HandoffObserver(c, team=True), BareTextFinalizeObserver()],
    )

    assert c.tool_text_corrections == MAX_TOOL_TEXT_CORRECTIONS
    assert c.prompts == MAX_HANDOFF_PROMPTS
    # Bounded by construction: one correction, the reminder budget, one close.
    assert client.calls == MAX_HANDOFF_PROMPTS + 2
    assert result.metadata.get("final_answer") == plain
    assert result.stopped_by == "final_answer"
    assert result.metadata["handoff"]["outcome"] == "missing"
    assert c.attempts == 0

    handoff_task = next(task for task in snapshot_tasks("main") if task["id"] == board_id)
    assert handoff_task["resolution"] == "blocked"
    assert handoff_task["gap"]
    assert handoff_task["notes"]


@pytest.mark.parametrize(
    "text,expected",
    [
        (INCIDENT_TURN_14_TEXT, "create_file"),
        ('<tool_call>{"name": "read_file"}</tool_call>', "tool_call"),
        ('<tool_response>{"ok": true, "outcome": "registered"}</tool_response>', "tool_response"),
        ("<function=read_file><parameter=path>/a</parameter></function>", "function"),
        # Prose about the protocol is not a call: open tags and code spans.
        ("Use the <tool_call> tag to describe the protocol.", None),
        ("Inline `<function>` inside a sentence.", None),
        ("Inline `<create_file></create_file>` example.", None),
        ("No code block: `<create_file>` is an open tag with no close.", None),
        ("```xml\n<create_file><path>/a</path></create_file>\n```", None),
        ("收盘价 41.79，最高 66.88，监控未开启。", None),
        ("", None),
    ],
)
def test_only_executable_markup_counts_as_unresolved_tool_text(text, expected):
    assert unresolved_tool_text(text) == expected
