"""Exercise node/Worker wiring, not just a hand-constructed observer list."""

import json
import os
from argparse import Namespace
from types import SimpleNamespace

import pytest

from frontier_agent.components.agent_bus import AgentBus
from frontier_agent.core.llm import LLMResponse
from frontier_agent.core.runtime.loop.model_profile import ModelProfile
from frontier_agent.core.runtime.registries import services as registry
from frontier_agent.core.runtime.resources.manager import ResourceManager
from tests.test_context_inheritance import db as _db
from tests.test_handoff_controller import channel as _channel
from tests.test_handoff_controller import controller
from workflows._shared.handoff import HANDOFF_KEY, current_handoff

channel = _channel
db = _db


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("role", ["team", "single"])
async def test_real_node_keeps_completion_fact_separate_from_answer(
    tmp_path, monkeypatch, role, bound
):
    if role == "team":
        from workflows.agent_team.nodes import main_agent as node
    else:
        from workflows.stateful_react_agent.nodes import main_agent as node
    c, port = controller(role, "revision" if role == "team" else "reply")

    class Client:
        model = "offline"
        calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            return LLMResponse(
                content="Partial analysis: the required primary source is unavailable."
            )

    client = Client()
    profile = {
        "llm": {"max_tokens": 2048},
        "agent": {
            "planning_mode": False,
            "reporter": False,
            "main_max_turns": 2,
            "max_turns": 2,
            "direct": role == "single",
            "context_compaction": "off",
            "replay_max_tokens": 0,
            "reasoning_only_timeout_s": 0,
            "reasoning_only_max_tokens": 0,
        },
    }
    monkeypatch.setattr(
        node,
        "_resolve_llm_and_profile",
        lambda *a, **kw: (
            client,
            profile,
            ModelProfile(model_id="offline", provider="openai"),
        ),
    )
    monkeypatch.setattr(node, "resolve_sandbox_mode", lambda *a: "bwrap")
    monkeypatch.setattr(node, "_resolve_worktree_root", lambda *a: tmp_path)
    monkeypatch.setattr(node, "_resolve_trajectory_dir", lambda *a: tmp_path / "trace")
    monkeypatch.setattr(
        node, "_resolve_conversation_path", lambda *a: tmp_path / "conversation.json"
    )
    if role == "team":
        monkeypatch.setattr(node, "_resolve_profile_tools", lambda *a, **kw: ([], []))
        monkeypatch.setattr(node, "bwrap_available", lambda: False)
        monkeypatch.setattr(
            node, "_resolve_sandbox_binds", lambda *a: ((), (), tmp_path / "outputs")
        )
        call = node.main_agent_node
    else:
        monkeypatch.setattr(node, "_tools_for_stateful_react", lambda *a: [])
        monkeypatch.setattr(node, "_resolve_sandbox_binds", lambda *a: ((), tmp_path / "outputs"))
        call = node.react_agent_node
    saved = registry.snapshot()
    registry.register(AgentBus, AgentBus())
    registry.register(ResourceManager, object())
    try:
        result = await call(
            {
                "original_question": "Summarize the available evidence",
                "metadata": {
                    "run_id": str(c.contract.run_id),
                    "bus_task_id": "main",
                    "research_intake": False,
                    **({HANDOFF_KEY: c} if bound else {}),
                },
            },
            SimpleNamespace(task_id="main"),
        )
    finally:
        registry.restore(saved)
    assert result["final_answer"]
    assert client.calls == 1
    assert current_handoff() is None
    if bound:
        assert result["handoff"]["outcome"] == "missing"
        assert not result["handoff"]["persisted"]
        assert port.calls == 1
    else:
        assert "handoff" not in result
        assert port.calls == 0


async def test_worker_loads_advertised_contract_and_records_local_result(db, channel, monkeypatch):
    from server import worker
    from server.config import run_dir_for

    c, _, _, operations = channel
    captured = {}

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def run(self, instruction, *, meta=None, **kwargs):
            captured.update(meta)
            return {"final_answer": "Research stopped without a handoff."}

    monkeypatch.setattr("benchmarks.public.core.kernel_adapter.BenchmarkSession", Session)
    rid = c.contract.run_id.hex
    args = Namespace(
        run_id=rid,
        session_id="s",
        turn_index=1,
        prompt="q",
        prompt_addendum="",
        pipeline_id="stateful-react-agent",
        backend="native",
        wall_time=10,
        max_turns=5,
        model="",
        base_url="",
        api_key="",
        agent_tools="",
        business_prefix=0,
    )
    saved = dict(os.environ)
    try:
        assert await worker.run_once(args) == 0
    finally:
        os.environ.clear()
        os.environ.update(saved)
    assert captured[HANDOFF_KEY].contract == c.contract
    assert "resolve_super_link_handoff" in captured["profile_overrides"]["agent"]["agent_tools"]
    summary = json.loads((run_dir_for(rid) / "summary.json").read_text())
    assert summary["handoff"]["outcome"] == "missing"
    assert not summary["handoff"]["persisted"]
    assert operations == ["handoff_contract"]
