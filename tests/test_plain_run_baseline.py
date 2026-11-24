"""Task 03 施工项 3: one ordinary, unbound Run under both Super-link settings.

Every comparison here is a differential, never a golden value: the identical
scripted task runs once with ``super_link_enabled`` off and once on, and the two
observations must be indistinguishable. "Unbound" is the shared premise — no
space, no handoff contract, no delivery channel — so a difference can only be
the switch leaking into ordinary work.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from frontier_agent.core.llm import LLMResponse
from frontier_agent.core.loop_types import LoopConfig
from frontier_agent.core.runtime.loop.agent_loop import run_agent_loop
from frontier_agent.core.tool import tool
from server import store
from server.approval import (
    ApprovalDecision,
    ApprovalGate,
    ApprovalObserver,
    assess_web_tool_risk,
)
from server.config import get_config
from server.orchestrator import Orchestrator
from server.super_link import models as sl
from tests.test_super_link_evidence_register_tool import _launch_super_link

SETTINGS = (False, True)
ARTIFACT = "revenue grew 12%\n"
RUN_HEX = re.compile(r"\b[0-9a-f]{32}\b")
RUN_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")


def _set_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(get_config(), "super_link_enabled", enabled)


async def _init_db() -> None:
    await store.init_db()
    async with store.get_engine().begin() as connection:
        await connection.run_sync(sl.Base.metadata.create_all)


async def _collaboration_rows() -> dict[str, int]:
    """Row counts of every collaboration table a plain Run must never touch."""
    async with store.get_sessionmaker()() as session:
        return {
            name: await session.scalar(select(func.count()).select_from(table))
            for name, table in sl.Base.metadata.tables.items()
        }


def _tree(base: Path) -> dict[str, str]:
    """Relative path → content hash, so two runs compare artifact for artifact."""
    return {
        str(path.relative_to(base)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(base.rglob("*"))
        if path.is_file()
    }


def _normalised(argv: list[str]) -> list[str]:
    """Drop the values that legitimately differ between two launches."""
    return [RUN_UUID.sub("<uuid>", RUN_HEX.sub("<run>", arg)) for arg in argv]


class _ScriptedClient:
    """Two calls: one tool call, then a final answer. No model, no randomness."""

    model = "offline-scripted"

    def __init__(self, tool_name: str, arguments: dict) -> None:
        self._tool_name = tool_name
        self._arguments = arguments
        self.calls: list[list[dict]] = []
        self.offered: list[list[str]] = []

    async def chat(self, messages, **kwargs):
        self.calls.append(json.loads(json.dumps(messages, default=str, sort_keys=True)))
        self.offered.append([t["function"]["name"] for t in kwargs.get("tools") or []])
        if len(self.calls) == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": self._tool_name,
                            "arguments": json.dumps(self._arguments),
                        },
                    }
                ],
                finish_reason="tool_calls",
            )
        return LLMResponse(content="done", tool_calls=[])


def _staging_tool(base: Path, executed: list[tuple[str, str]]):
    """A deterministic writer: the same arguments always produce the same bytes."""

    @tool
    async def stage_dataset(name: str) -> str:
        """Write one deterministic artifact into this Run's outputs directory.

        Args:
            name: logical dataset name.
        """
        target = base / "outputs" / f"{name}.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(ARTIFACT, encoding="utf-8")
        executed.append((name, str(target.relative_to(base))))
        return f"staged {name}"

    return stage_dataset


async def _plain_run(monkeypatch, tmp_path, enabled, *, observers=()):
    """Run the same scripted task; return everything observable about it."""
    _set_enabled(monkeypatch, enabled)
    base = tmp_path / ("enabled" if enabled else "disabled")
    executed: list[tuple[str, str]] = []
    client = _ScriptedClient("stage_dataset", {"name": "alpha"})
    await run_agent_loop(
        llm=client,
        system_prompt="Answer the research question from the staged dataset.",
        user_message="Stage alpha, then report.",
        config=LoopConfig(task_id="run", role_id="researcher", max_turns=4),
        tools=[_staging_tool(base, executed)],
        observers=list(observers),
    )
    return {
        "base": base,
        "calls": client.calls,
        "offered": client.offered,
        "executed": executed,
        "artifacts": _tree(base),
    }


async def _seed_owner():
    async with store.get_sessionmaker().begin() as session:
        user = store.User(username=uuid.uuid4().hex, password_hash="unused")
        session.add(user)
        await session.flush()
        research = store.Session(user_id=user.id, title="plain run baseline")
        session.add(research)
        await session.flush()
        return user.id, research.id


async def _seed_run(user_id, session_id, status="completed"):
    async with store.get_sessionmaker().begin() as session:
        run = store.Run(
            session_id=session_id,
            user_id=user_id,
            status=status,
            pipeline_id="stateful-react-agent",
            prompt="Stage alpha, then report.",
            run_dir="unused-baseline-directory",
            finished_at=datetime.now(UTC),
        )
        session.add(run)
        await session.flush()
        return run.id


async def _head_payload(session_id):
    async with store.get_sessionmaker()() as session:
        row = await session.scalar(
            select(store.SessionConversation).where(
                store.SessionConversation.session_id == session_id
            )
        )
        return row.payload if row is not None else None


# — 1. calls: model calls and the tool sequence —————————————————————


async def test_unbound_run_makes_the_same_model_and_tool_calls(monkeypatch, tmp_path):
    await _init_db()
    disabled = await _plain_run(monkeypatch, tmp_path, False)
    rows_off = await _collaboration_rows()
    enabled = await _plain_run(monkeypatch, tmp_path, True)
    rows_on = await _collaboration_rows()

    assert len(disabled["calls"]) == len(enabled["calls"])
    # Two turns at least; the loop's own no-tool nudge may add a third. The
    # count itself is not the baseline — its equality under both settings is.
    assert len(disabled["calls"]) >= 2
    assert enabled["calls"] == disabled["calls"]
    assert enabled["offered"] == disabled["offered"]
    assert enabled["executed"] == disabled["executed"] == [("alpha", "outputs/alpha.txt")]
    # The switch adds no collaboration write of any kind. Ordinary dispatch rows
    # are not part of this set, so their presence would never fail this check.
    assert rows_off == rows_on
    assert set(rows_on.values()) == {0}


# — 2. completion path: the launch contract ————————————————————————


async def test_plain_launch_is_identical_with_the_feature_on_or_off(monkeypatch, tmp_path):
    await _init_db()
    probed_off: list = []
    probed_on: list = []
    env_off: dict = {}
    env_on: dict = {}
    off_argv, off_bridge = await _launch_super_link(
        monkeypatch,
        tmp_path,
        contract=3,
        evidence_version=3,
        attached=False,
        enabled=False,
        prepared_calls=probed_off,
        captured_env=env_off,
    )
    on_argv, on_bridge = await _launch_super_link(
        monkeypatch,
        tmp_path,
        contract=3,
        evidence_version=3,
        attached=False,
        enabled=True,
        prepared_calls=probed_on,
        captured_env=env_on,
    )

    assert _normalised(off_argv) == _normalised(on_argv)
    assert off_bridge is None and on_bridge is None
    # With the feature on, an unbound run is still probed and the probe is
    # allowed to find nothing; that probe must not change the launch contract.
    assert not probed_off
    assert len(probed_on) == 1
    # No delivery channel, token or v3 instruction reaches it either way. A
    # ``--prompt-addendum`` of its own is legitimate and is not asserted here.
    assert not any("证据契约" in arg for arg in on_argv + off_argv)
    assert not any("super-link" in arg.lower() for arg in on_argv + off_argv)
    # The capability travels through the environment, so check it there too.
    assert "FRONTIER_SUPER_LINK_CHANNEL" not in env_off
    assert "FRONTIER_SUPER_LINK_CHANNEL" not in env_on


# — 3. artifacts ————————————————————————————————————————————————


async def test_plain_run_artifacts_do_not_depend_on_the_switch(monkeypatch, tmp_path):
    await _init_db()
    disabled = await _plain_run(monkeypatch, tmp_path, False)
    enabled = await _plain_run(monkeypatch, tmp_path, True)

    assert disabled["artifacts"] == enabled["artifacts"]
    assert set(enabled["artifacts"]) == {"outputs/alpha.txt"}
    for run in (disabled, enabled):
        # Evidence staging exists only after a prepare, which this Run never asks
        # for; a baseline must prove its absence rather than assume it.
        assert not (run["base"] / "outputs" / "scratch").exists()
        assert not any("superlink-evidence" in path for path in run["artifacts"])


# — 4. continuity ————————————————————————————————————————————————


async def test_continuity_carrier_is_written_identically(monkeypatch, tmp_path):
    await _init_db()
    user_id, session_id = await _seed_owner()
    payload = json.dumps(
        {
            "conversation": [
                {"role": "user", "content": "Stage alpha, then report."},
                {"role": "assistant", "content": "done"},
            ]
        },
        sort_keys=True,
    )

    snapshots = []
    for enabled in SETTINGS:
        _set_enabled(monkeypatch, enabled)
        run_id = await _seed_run(user_id, session_id)
        await store.upsert_session_conversation(
            session_id=session_id,
            payload=payload,
            run_id=run_id,
            pipeline_id="stateful-react-agent",
        )
        source = await store.read_run_context_source(run_id=run_id)
        assert source is not None
        assert source.native_payload == payload
        snapshots.append(
            (
                source.native_payload,
                source.native_sha256,
                source.pipeline_id,
                await _head_payload(session_id),
            )
        )

    # Saved and read back through the same carrier and the same bytes. The
    # next-turn replay itself is covered by tests/test_context_inheritance.py;
    # this case only claims the save/read halves of the carrier.
    assert snapshots[0] == snapshots[1]
    assert snapshots[1][3] == payload


# — 5. ordinary tool approval ————————————————————————————————————


async def _approval_run(monkeypatch, tmp_path, enabled, decision, run_id):
    _set_enabled(monkeypatch, enabled)
    # The premise of the scenario: an unrecognised tool is confirm-level, so it
    # genuinely parks on the human gate instead of running unprompted.
    assert (
        assess_web_tool_risk("stage_dataset", {"name": "alpha"}, str(tmp_path)).level == "confirm"
    )

    gate = ApprovalGate()
    events: list[dict] = []
    executed: list[str] = []

    @tool
    async def stage_dataset(name: str) -> str:
        """Stage one dataset.

        Args:
            name: logical dataset name.
        """
        executed.append(name)
        return f"staged {name}"

    def emit(event: dict) -> None:
        events.append(event)
        if event.get("type") == "approval_requested":
            gate.resolve(
                str(event["approval_id"]),
                ApprovalDecision(decision=decision, source="user"),
            )

    await run_agent_loop(
        llm=_ScriptedClient("stage_dataset", {"name": "alpha"}),
        system_prompt="Stage the dataset before answering.",
        user_message="Stage alpha, then report.",
        config=LoopConfig(task_id=run_id.hex, role_id="researcher", max_turns=3),
        tools=[stage_dataset],
        observers=[ApprovalObserver(gate, emit, cwd=str(tmp_path), timeout=5.0)],
    )
    return events, executed


async def _persist_controls(events, run_id, session_id, user_id):
    """Feed the real event sink, then read the durable approval record back."""
    orchestrator = Orchestrator()
    handle = SimpleNamespace(
        run_id=run_id.hex,
        _params={"session_uuid": session_id, "user_id": user_id},
    )
    for event in events:
        await orchestrator._persist_control_event(handle, event)
    async with store.get_sessionmaker()() as session:
        rows = list(
            await session.scalars(
                select(store.ControlRecord).where(
                    store.ControlRecord.run_id == run_id,
                    store.ControlRecord.kind == store.CONTROL_KIND_APPROVAL,
                )
            )
        )
        return [(row.status, row.decision) for row in rows]


@pytest.mark.parametrize(
    ("decision", "status", "runs"),
    [
        ("once", store.APPROVAL_ADOPTED, 1),
        ("reject", store.APPROVAL_REJECTED, 0),
    ],
)
async def test_plain_approval_chain_matches_under_both_settings(
    monkeypatch, tmp_path, decision, status, runs
):
    await _init_db()
    user_id, session_id = await _seed_owner()

    observed = []
    for enabled in SETTINGS:
        run_id = await _seed_run(user_id, session_id)
        events, executed = await _approval_run(monkeypatch, tmp_path, enabled, decision, run_id)
        controls = await _persist_controls(events, run_id, session_id, user_id)
        observed.append(([event.get("type") for event in events], len(executed), controls))

    assert observed[0] == observed[1]
    types, executed, controls = observed[1]
    assert types == ["approval_requested", "approval_resolved"]
    assert executed == runs
    assert controls == [(status, decision)]
