"""Completion contract behavior across real loops, transport, and adversarial receipts."""

import asyncio
import copy
import json
import time
from contextlib import contextmanager
from uuid import uuid4

import pytest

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
from frontier_agent.core.runtime.loop.agent_loop import run_agent_loop
from plugins.tools.super_link import resolve_super_link_handoff
from tests.test_team_atomic_delivery import turn_context
from workflows._shared.handoff import (
    HANDOFF_KEY,
    HANDOFF_TOOLS,
    HandoffContract,
    HandoffController,
    HandoffObserver,
    current_handoff,
)
from workflows._shared.handoff_channel import load_handoff_channel, super_link_tool_names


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
        assert c.exhausted and c.attempts == 1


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


async def test_two_attempt_cap_also_blocks_out_of_schema_late_tool():
    c, _ = controller()
    ctx = turn_context(turn=1, max_turns=10)
    with scope_for(c):
        assert c.offer(ctx)
        ctx.turn = 2
        assert c.offer(ctx)
        ctx.turn = 3
        assert c.offer(ctx) is None
        denial = await HandoffObserver(c).on_tool_call(
            ctx,
            {
                "name": "register_super_link_delivery",
                "args": {},
            },
        )
        assert denial and denial.skip_is_error
        assert c.attempts == 2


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
