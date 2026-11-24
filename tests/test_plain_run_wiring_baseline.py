"""Task 03 施工项 3, wiring layer: an ordinary unbound Run, both settings.

The kernel-level file (``test_plain_run_baseline``) proves the loop itself is
switch-blind. These cases cover the two seams it cannot reach:

* host completion — a mocked Worker drives the real ``Orchestrator._spawn``
  contract, so the collaboration-only ``witness_exit``/``finalize`` steps have
  to prove they are *not* entered for an unbound Run;
* transport of history — the replay and worker-handoff paths must hand over the
  stored dump verbatim and never mix the ``turns`` transcript back in.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import AsyncMock

from frontier_agent.components.observers.conversation_snapshot import (
    build_dump,
    select_replay,
    tool_schema_sha256,
)
from frontier_agent.core.llm import LLMResponse
from frontier_agent.core.loop_types import LoopConfig, LoopPolicy
from frontier_agent.core.runtime.loop.agent_loop import run_agent_loop
from server import orchestrator as orch_mod
from server import store
from tests.test_plain_run_baseline import (
    _init_db,
    _seed_owner,
    _seed_run,
    _set_enabled,
)

_SYSTEM = "SYSTEM PROMPT"
_PIPELINE = "stateful-react-agent"
_NODE = "agent_team_main"


# — host completion: the collaboration finalizers stay out of a plain Run —


async def _host_completion(monkeypatch, tmp_path, enabled):
    """Drive the real ``_spawn`` finally-block with a mocked Worker process."""
    _set_enabled(monkeypatch, enabled)
    user_id, session_id = await _seed_owner()
    run_id = await _seed_run(user_id, session_id, status="queued")

    reader = asyncio.StreamReader()
    reader.feed_data(
        json.dumps(
            {
                "type": "run_finished",
                "ok": True,
                "final_answer": "done",
                "stopped_by": "no_tool",
            }
        ).encode("utf-8")
        + b"\n"
    )
    reader.feed_eof()
    handle = orch_mod.RunHandle(
        run_id=run_id.hex,
        session_id=str(session_id),
        proc=SimpleNamespace(returncode=0, stdout=reader, pid=0),
    )

    witnessed = AsyncMock()
    finalized = AsyncMock()
    link_ingest = AsyncMock()
    plain_ingest = AsyncMock()
    captured: dict = {}

    async def fake_launch(self, launch_run_id, params):
        captured.update(params)
        return handle

    orchestrator = orch_mod.Orchestrator()
    monkeypatch.setattr(orchestrator, "_acquire_slot", AsyncMock())
    monkeypatch.setattr(orchestrator, "_release_slot", AsyncMock())
    monkeypatch.setattr(orchestrator, "_ingest_conversation", plain_ingest)
    monkeypatch.setattr(orchestrator, "_ingest_link_conversation", link_ingest)
    monkeypatch.setattr(orch_mod.Orchestrator, "_launch", fake_launch)
    monkeypatch.setattr(orch_mod, "is_watch_run", AsyncMock(return_value=False))
    monkeypatch.setattr("server.config.run_dir_for", lambda rid: tmp_path / rid)
    monkeypatch.setattr("server.super_link.runtime.witness_exit", witnessed)
    monkeypatch.setattr("server.super_link.runtime.finalize", finalized)

    await asyncio.wait_for(
        orchestrator._spawn(
            run_id=run_id.hex,
            session_id=str(session_id),
            session_uuid=session_id,
            prompt="Stage alpha, then report.",
            user_id=user_id,
        ),
        timeout=15,
    )

    async with store.get_sessionmaker()() as session:
        run = await session.get(store.Run, run_id)
        terminal = (run.status, run.finished_at is not None)

    return {
        "terminal": terminal,
        "witness_exit": witnessed.await_count,
        "finalize": finalized.await_count,
        "link_ingest": link_ingest.await_count,
        "plain_ingest": plain_ingest.await_count,
        "bound": captured.get("_super_link_bound", False),
        "super_link_context": captured.get("_super_link") is not None,
    }


async def test_plain_run_completion_never_enters_collaboration_finalization(monkeypatch, tmp_path):
    await _init_db()
    off = await _host_completion(monkeypatch, tmp_path, False)
    on = await _host_completion(monkeypatch, tmp_path, True)

    assert off == on
    # The ordinary terminal state is reached under both settings.
    assert on["terminal"] == ("completed", True)
    # Neither the exit witness nor the finalization gate is entered, even with
    # the feature switched on: an unbound Run has no contract to settle.
    assert on["witness_exit"] == 0
    assert on["finalize"] == 0
    assert on["super_link_context"] is False
    assert on["bound"] is False
    # Continuity takes the ordinary ingestion path, not the collaboration one.
    assert on["plain_ingest"] == 1
    assert on["link_ingest"] == 0


async def test_host_stages_the_session_carrier_without_turns_under_both_settings(monkeypatch):
    """Read the real session head through _spawn and stage it through _launch.

    Only the external process, credentials and watch socket are replaced. The
    history read, binding probe, staging and ordinary completion remain real.
    """
    from server.config import run_dir_for
    from server.watch_bridge import WatchBridge

    await _init_db()
    user_id, session_id = await _seed_owner()
    prior_run = await _seed_run(user_id, session_id)
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": "Prior research question"},
        {"role": "assistant", "content": "Authoritative carrier answer: e\u0301 / é"},
    ]
    payload = json.dumps(
        build_dump(
            messages=messages,
            system_prompt=_SYSTEM,
            tool_names=[],
            tools_hash=tool_schema_sha256([]),
            thinking_format="none",
            pipeline_id=_PIPELINE,
            node_id=_NODE,
        ),
        ensure_ascii=False,
        indent=2,
    )
    await store.upsert_session_conversation(
        session_id=session_id,
        payload=payload,
        run_id=prior_run,
        pipeline_id=_PIPELINE,
    )
    marker = f"TURNS-ONLY-{uuid.uuid4().hex}"
    for role in ("user", "assistant"):
        await store.append_turn(session_id=session_id, role=role, content=marker)
    assert any(marker in turn.content for turn in await store.list_turns(session_id=session_id))

    observed = []

    async def spawn_worker(*argv, **kwargs):
        run_id = argv[argv.index("--run-id") + 1]
        staged = (run_dir_for(run_id) / "prior_conversation.json").read_bytes()
        observed.append(staged)
        # Inspect at the process boundary, before a worker could change anything.
        assert staged == payload.encode("utf-8")
        assert marker.encode() not in staged
        assert marker not in "\n".join(argv)
        assert "FRONTIER_SUPER_LINK_CHANNEL" not in kwargs["env"]
        reader = asyncio.StreamReader()
        reader.feed_data(b'{"type":"run_finished","ok":true,"final_answer":"done"}\n')
        reader.feed_eof()
        return SimpleNamespace(returncode=0, stdout=reader, stdin=None, pid=0)

    monkeypatch.setattr(orch_mod.asyncio, "create_subprocess_exec", spawn_worker)
    monkeypatch.setattr(
        orch_mod, "_readonly_semantic_worker_command", lambda command, **_kwargs: command
    )
    monkeypatch.setattr(WatchBridge, "start", AsyncMock(return_value="test-watch-channel"))
    monkeypatch.setattr(WatchBridge, "close", AsyncMock())

    for enabled in (False, True):
        _set_enabled(monkeypatch, enabled)
        run_id = await _seed_run(user_id, session_id, status="queued")
        orchestrator = orch_mod.Orchestrator()
        monkeypatch.setattr(orchestrator, "_resolve_llm_env", AsyncMock(return_value=None))
        await asyncio.wait_for(
            orchestrator._spawn(
                run_id=run_id.hex,
                session_id=str(session_id),
                session_uuid=session_id,
                user_id=user_id,
                pipeline_id=_PIPELINE,
                prompt="Continue from the stored research",
                turn_index=2,
            ),
            timeout=15,
        )
        async with store.get_sessionmaker()() as session:
            run = await session.get(store.Run, run_id)
            assert run.status == "completed"
        head = await store.read_session_context_head(session_id=session_id)
        assert head.run_id == prior_run
        assert head.native_payload == payload

    assert observed == [payload.encode("utf-8"), payload.encode("utf-8")]


# — transport: the stored dump, never the turns transcript —————————


class _RecordingClient:
    """Records every request verbatim, then answers in plain text."""

    model = "recording"

    def __init__(self) -> None:
        self.requests: list[list[dict]] = []

    async def chat(self, messages, **kwargs):
        del kwargs
        self.requests.append([dict(message) for message in messages])
        return LLMResponse(content="answer", finish_reason="stop")


async def _replay_requests(monkeypatch, enabled):
    _set_enabled(monkeypatch, enabled)
    llm = _RecordingClient()
    config = LoopConfig(max_turns=4, loop_policy=LoopPolicy(no_tool_behavior="stop"))

    first = await run_agent_loop(
        system_prompt=_SYSTEM,
        user_message="Q1",
        llm=llm,
        tools=[],
        config=config,
    )
    payload = json.dumps(
        build_dump(
            messages=first.messages,
            system_prompt=_SYSTEM,
            tool_names=[],
            tools_hash=tool_schema_sha256([]),
            thinking_format="none",
            pipeline_id=_PIPELINE,
            node_id=_NODE,
        ),
        ensure_ascii=False,
    )
    replayed, decision = select_replay(
        payload,
        system_prompt=_SYSTEM,
        tool_names=[],
        tools_hash=tool_schema_sha256([]),
        thinking_format="none",
        pipeline_id=_PIPELINE,
        node_id=_NODE,
    )
    assert decision["decision"] == "used"
    await run_agent_loop(
        system_prompt=_SYSTEM,
        user_message="Q2",
        llm=llm,
        tools=[],
        config=config,
        initial_messages=replayed,
    )
    return llm.requests


async def test_replay_request_never_carries_the_turns_text(monkeypatch):
    await _init_db()
    _uid, session_id = await _seed_owner()
    marker = f"TURNS-ONLY-{uuid.uuid4().hex}"
    await store.append_turn(session_id=session_id, role="user", content=marker)
    await store.append_turn(session_id=session_id, role="assistant", content=marker)

    off = await _replay_requests(monkeypatch, False)
    on = await _replay_requests(monkeypatch, True)

    assert off == on
    # The transcript lives in ``turns``; the next request is built from the dump
    # alone, so the marker cannot appear in any model request.
    assert marker not in json.dumps(on, ensure_ascii=False)
    assert [message["role"] for message in on[0]] == ["system", "user"]


async def _worker_handoff(monkeypatch, tmp_path, enabled, marker):
    """Run the real worker entry; return what it handed to the workflow."""
    from server import worker as worker_mod

    _set_enabled(monkeypatch, enabled)
    _uid, session_id = await _seed_owner()
    await store.append_turn(session_id=session_id, role="user", content=marker)
    await store.append_turn(session_id=session_id, role="assistant", content=marker)

    run_id = uuid.uuid4().hex
    run_root = tmp_path / run_id
    run_root.mkdir(parents=True)
    payload = '{"schema": "conversation-dump/1", "messages": []}'
    (run_root / "prior_conversation.json").write_text(payload, encoding="utf-8")

    captured: dict = {}

    class FakeBenchmarkSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def run(self, instruction, *, meta=None, pipeline_id="", extra_input=None):
            captured["extra_input"] = extra_input or {}
            captured["meta"] = meta or {}
            return {"final_answer": "ok", "replay_decision": {"decision": "used"}}

    monkeypatch.setattr(
        "benchmarks.public.core.kernel_adapter.BenchmarkSession",
        FakeBenchmarkSession,
    )
    monkeypatch.setattr(
        "server.config.run_dir_for",
        lambda rid: run_root if rid == run_id else tmp_path / rid,
    )

    args = Namespace(
        run_id=run_id,
        session_id=str(session_id),
        turn_index=2,
        prompt="q",
        prompt_addendum="",
        pipeline_id=_PIPELINE,
        backend="native",
        wall_time=10,
        max_turns=5,
        model="",
        base_url="",
        api_key="",
        agent_tools="",
        business_prefix=0,
    )
    # ``run_once`` installs per-run environment variables by contract.
    env_snapshot = dict(os.environ)
    try:
        assert await worker_mod.run_once(args) == 0
    finally:
        os.environ.clear()
        os.environ.update(env_snapshot)
    return payload, captured


async def test_worker_hands_the_dump_over_without_the_turns_text(monkeypatch, tmp_path):
    await _init_db()
    marker = f"TURNS-ONLY-{uuid.uuid4().hex}"

    payload, off = await _worker_handoff(monkeypatch, tmp_path / "off", False, marker)
    _, on = await _worker_handoff(monkeypatch, tmp_path / "on", True, marker)

    assert off["extra_input"] == on["extra_input"]
    # The dump crosses the boundary verbatim ...
    assert on["extra_input"]["replay_payload"] == payload
    # ... and the session transcript does not ride along with it. ``meta`` holds
    # callables, hence ``default=str``; nothing here is compared for equality.
    assert marker not in json.dumps(on, ensure_ascii=False, default=str)
