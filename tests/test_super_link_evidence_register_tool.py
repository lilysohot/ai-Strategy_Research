"""Task 03: v3 registration params, capability gating and the real call chain."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import ClassVar

import pytest
from sqlalchemy import func, select

from server import store
from server.config import run_dir_for
from server.super_link import events, handoff, runtime, service
from server.super_link import models as sl
from server.super_link.contracts import (
    CollaborationError,
    DeliveryContent,
    content_digest,
    parse_content,
)
from tests.test_super_link import make_run
from tests.test_super_link_evidence_prepare import _env, _prepare, _selection


@pytest.fixture
def captured(monkeypatch):
    calls: list[tuple[str, dict]] = []

    async def fake(operation: str, payload: dict) -> str:
        calls.append((operation, payload))
        return json.dumps({"ok": True, "echo": operation})

    from plugins.tools import super_link as module

    monkeypatch.setattr(module, "_call_channel", fake)
    return calls


async def _register(tool_args):
    from plugins.tools import super_link as module

    return await module.register_super_link_delivery.ainvoke(tool_args)


async def test_v3_payload_carries_declaration_package_and_gaps(captured):
    package_id = str(uuid.uuid4())
    out = await _register(
        {
            "recipient_id": str(uuid.uuid4()),
            "registration_key": str(uuid.uuid4()),
            "body": "毛利率 41%，依据已归档材料",
            "declaration": "materials_support",
            "package_id": package_id,
            "package_version": 1,
            "package_digest": "a" * 64,
            "gaps": [{"code": "stale_data", "detail": "数据截至上季度"}],
        }
    )
    assert json.loads(out)["ok"] is True
    operation, payload = captured[-1]
    assert operation == "register"
    content = payload["content"]
    assert content["schema_version"] == 3
    assert content["body"].startswith("毛利率")
    assert content["declaration"] == "materials_support"
    assert content["package"] == {
        "package_id": package_id,
        "package_version": 1,
        "package_digest": "a" * 64,
    }
    assert content["gaps"] == [{"code": "stale_data", "detail": "数据截至上季度"}]


@pytest.mark.parametrize("declaration", ["materials_support", "independent_verification"])
async def test_material_declaration_without_package_is_rejected_locally(captured, declaration):
    out = await _register(
        {
            "recipient_id": str(uuid.uuid4()),
            "registration_key": str(uuid.uuid4()),
            "body": "claim",
            "declaration": declaration,
        }
    )
    assert json.loads(out)["error"] == "evidence_package_required"
    assert captured == []


async def test_package_and_artifacts_are_mutually_exclusive(captured):
    out = await _register(
        {
            "recipient_id": str(uuid.uuid4()),
            "registration_key": str(uuid.uuid4()),
            "body": "claim",
            "declaration": "materials_support",
            "package_id": str(uuid.uuid4()),
            "package_version": 1,
            "package_digest": "b" * 64,
            "artifacts": [{"rel_path": "report.md", "sha256": "c" * 64}],
        }
    )
    assert json.loads(out)["error"] == "evidence_contract_conflict"
    assert captured == []


async def test_no_material_facts_may_omit_the_package(captured):
    out = await _register(
        {
            "recipient_id": str(uuid.uuid4()),
            "registration_key": str(uuid.uuid4()),
            "body": "仅确认收到，无材料结论",
            "declaration": "no_material_facts",
        }
    )
    assert json.loads(out)["ok"] is True
    content = captured[-1][1]["content"]
    assert content["schema_version"] == 3
    assert "package" not in content
    assert content["declaration"] == "no_material_facts"


async def test_legacy_payload_shape_is_unchanged(captured):
    await _register(
        {
            "recipient_id": str(uuid.uuid4()),
            "registration_key": str(uuid.uuid4()),
            "body": "plain",
        }
    )
    assert captured[-1][1]["content"]["schema_version"] == 1

    await _register(
        {
            "recipient_id": str(uuid.uuid4()),
            "registration_key": str(uuid.uuid4()),
            "body": "with file",
            "artifacts": [{"rel_path": "out/report.md", "sha256": "d" * 64}],
        }
    )
    content = captured[-1][1]["content"]
    assert content["schema_version"] == 2
    assert content["artifacts"]


async def test_host_rejects_legacy_content_when_contract_enabled(monkeypatch):
    _sessions, _uid, pair, binding, _run_dir = await _env(monkeypatch)
    payload = {
        "recipient_id": str(pair.single_id),
        "registration_key": str(uuid.uuid4()),
        "content": {"schema_version": 1, "body": "plain", "requests_execution": False},
    }
    with pytest.raises(CollaborationError, match="evidence_contract_required"):
        await runtime.register_from_worker(binding.run_id, payload)


async def test_prepare_register_publish_chain(monkeypatch):
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    result = await runtime.register_from_worker(
        binding.run_id,
        {
            "recipient_id": str(pair.single_id),
            "registration_key": str(uuid.uuid4()),
            "content": {
                "schema_version": 3,
                "body": "收入同比增长 12%，依据本方归档报告。",
                "declaration": "materials_support",
                "package": {
                    "package_id": prepared["package_id"],
                    "package_version": prepared["package_version"],
                    "package_digest": prepared["package_digest"],
                },
                "gaps": [],
            },
        },
    )
    assert result["ok"] is True
    message_id = uuid.UUID(result["message_id"])

    async with sessions.begin() as session:
        run = await session.get(store.Run, binding.run_id)
        run.status, run.finished_at = "completed", datetime.now(UTC)
        source = await session.get(store.RunContextSource, run.id)
        session.add(
            store.SessionConversation(
                session_id=run.session_id,
                payload=source.native_payload,
                updated_by_run_id=run.id,
            )
        )
    await runtime.witness_exit(binding.run_id, 0)
    async with sessions.begin() as session:
        published = await service.publish(session, binding=binding, message_id=message_id)
        await events.seal_changes(session)
    assert published.state == "published"

    async with sessions() as session:
        rows = list(
            await session.scalars(
                select(sl.SuperLinkEvidence).where(sl.SuperLinkEvidence.message_id == message_id)
            )
        )
        assert len(rows) == 1
        assert rows[0].item_key and rows[0].verification_scope_json is None
        assert rows[0].attests == "host_digest"


async def _settle_run(sessions, binding):
    """Mark the Run complete, commit continuity and record the exit witness."""
    async with sessions.begin() as session:
        run = await session.get(store.Run, binding.run_id)
        run.status, run.finished_at = "completed", datetime.now(UTC)
        source = await session.get(store.RunContextSource, run.id)
        session.add(
            store.SessionConversation(
                session_id=run.session_id,
                payload=source.native_payload,
                updated_by_run_id=run.id,
            )
        )
    await runtime.witness_exit(binding.run_id, 0)


async def _finish_and_publish(sessions, binding, message_id):
    await _settle_run(sessions, binding)
    async with sessions.begin() as session:
        published = await service.publish(session, binding=binding, message_id=message_id)
        await events.seal_changes(session)
    return published


async def test_single_run_prepares_registers_and_publishes_a_reply(monkeypatch):
    """Single follows the same rules; only the recipient and role differ."""
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch, role="single")
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    result = await runtime.register_from_worker(
        binding.run_id,
        {
            "recipient_id": str(pair.team_id),
            "registration_key": str(uuid.uuid4()),
            "content": {
                "schema_version": 3,
                "body": "单 Agent 回复：收入同比增长 12%，依据本方归档报告。",
                "declaration": "materials_support",
                "package": {
                    "package_id": prepared["package_id"],
                    "package_version": prepared["package_version"],
                    "package_digest": prepared["package_digest"],
                },
                "gaps": [],
            },
        },
    )
    assert result["ok"] is True
    message_id = uuid.UUID(result["message_id"])

    published = await _finish_and_publish(sessions, binding, message_id)
    assert published.state == "published"
    async with sessions() as session:
        message = await session.get(sl.SuperLinkMessage, message_id)
        assert message.sender_id == pair.single_id
        assert message.recipient_id == pair.team_id
        package = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        assert package.state == "registered"
        assert package.message_id == message_id


async def test_single_reply_registers_the_package_and_certifies_the_handoff(monkeypatch):
    """A Single formal reply answers a Team delivery: package and receipt both name it."""
    sessions, uid, pair, binding, _run_dir = await _env(monkeypatch)

    # 1. The original Team delivery, published and receipted on the Single side.
    async with sessions.begin() as session:
        parent = await service.register(
            session,
            binding=binding,
            recipient_id=pair.single_id,
            registration_key=uuid.uuid4(),
            content=DeliveryContent(body="请补充毛利率口径，并给出依据。"),
        )
        parent_id = parent.id
        await events.seal_changes(session)
    await _settle_run(sessions, binding)
    async with sessions.begin() as session:
        parent = await service.publish(session, binding=binding, message_id=parent_id)
        request_id = parent.request_id
        await events.seal_changes(session)
    async with sessions.begin() as session:
        await service.receive(session, parent_id)
        await events.seal_changes(session)

    # 2. The Single Run owes exactly one reply, frozen against that message.
    single = await make_run(sessions, uid, pair, role="single", status="running")
    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, pair.space_id)
        source_message = await session.get(sl.SuperLinkMessage, parent_id)
        await handoff.create(
            session,
            run_id=single.run_id,
            space_id=pair.space_id,
            participant_id=pair.single_id,
            goal_version=space.goal_version,
            seed=handoff.execution_seed(source_message),
        )
        await events.seal_changes(session)
    context = await runtime.prepare(single.run_id, None)
    assert context is not None and context["evidence_version"] == 3

    outputs = run_dir_for(single.run_id.hex) / "ws" / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(single, uuid.uuid4(), [_selection("report.md")])

    result = await runtime.register_from_worker(
        single.run_id,
        {
            "recipient_id": str(pair.team_id),
            "registration_key": str(uuid.uuid4()),
            "in_reply_to": str(parent_id),
            "content": {
                "schema_version": 3,
                "body": "单 Agent 正式回复：毛利率 41%，依据本方归档报告。",
                "declaration": "materials_support",
                "package": {
                    "package_id": prepared["package_id"],
                    "package_version": prepared["package_version"],
                    "package_digest": prepared["package_digest"],
                },
                "gaps": [],
            },
        },
    )

    assert result["ok"] is True
    assert result["state"] == "registered"
    assert result["handoff"] == {"outcome": "registered", "outcome_version": 2}
    reply_id = uuid.UUID(result["message_id"])

    async with sessions() as session:
        reply = await session.get(sl.SuperLinkMessage, reply_id)
        assert (reply.sender_id, reply.recipient_id) == (pair.single_id, pair.team_id)
        assert reply.in_reply_to == parent_id
        assert reply.request_id == request_id
        assert await session.get(sl.SuperLinkReceipt, parent_id) is not None

        # Registration, not the reply's own wording, owns the package.
        package = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(prepared["package_id"]))
        assert package.state == "registered"
        assert package.message_id == reply_id

        obligation = await session.get(sl.SuperLinkHandoff, single.run_id)
        assert obligation.expected_relation == "reply"
        assert obligation.source_message_id == parent_id
        assert obligation.outcome == "registered"
        assert obligation.message_id == reply_id


async def test_registered_body_is_preserved_byte_for_byte(monkeypatch):
    """Registration stores the submitted body verbatim; nothing strips or normalises."""
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    body = "  \n\t首行带缩进与制表符\r\nNFD e\u0301 / NFC \u00e9 混排\n结尾两个空格  \n"
    args = {
        "recipient_id": str(pair.single_id),
        "registration_key": str(uuid.uuid4()),
        "content": {
            "schema_version": 3,
            "body": body,
            "declaration": "materials_support",
            "package": {
                "package_id": prepared["package_id"],
                "package_version": prepared["package_version"],
                "package_digest": prepared["package_digest"],
            },
            "gaps": [],
        },
    }

    first = await runtime.register_from_worker(binding.run_id, args)
    message_id = uuid.UUID(first["message_id"])
    async with sessions() as session:
        stored = await session.get(sl.SuperLinkMessage, message_id)
        # Direct comparison, not a digest: a digest cannot expose an input that
        # was rewritten before it was hashed.
        assert stored.content_json["body"].encode("utf-8") == body.encode("utf-8")
        parsed = parse_content(stored.content_json)
        assert parsed.body.encode("utf-8") == body.encode("utf-8")
        assert content_digest(parsed) == stored.content_sha256

    # A byte-identical retry reuses the message and keeps the body intact.
    replay = await runtime.register_from_worker(binding.run_id, args)
    assert replay["message_id"] == first["message_id"]
    async with sessions() as session:
        stored = await session.get(sl.SuperLinkMessage, message_id)
        assert stored.content_json["body"].encode("utf-8") == body.encode("utf-8")

    # One extra trailing space is a different delivery, never a retry.
    changed = {**args, "content": {**args["content"], "body": body + " "}}
    with pytest.raises(CollaborationError, match="registration_key_conflict"):
        await runtime.register_from_worker(binding.run_id, changed)


@pytest.mark.parametrize("declaration", ["materials_support", "independent_verification"])
async def test_host_requires_a_package_for_any_material_declaration(monkeypatch, declaration):
    """The host mirror is authoritative: no package, no message, for either side."""
    sessions, _uid, pair, binding, _run_dir = await _env(monkeypatch)
    with pytest.raises(CollaborationError, match="evidence_package_required"):
        await runtime.register_from_worker(
            binding.run_id,
            {
                "recipient_id": str(pair.single_id),
                "registration_key": str(uuid.uuid4()),
                "content": {
                    "schema_version": 3,
                    "body": "收入同比增长 12%。",
                    "declaration": declaration,
                    "gaps": [],
                },
            },
        )
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkMessage)) == 0
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidence)) == 0


async def test_v3_registration_replay_reuses_the_message_and_the_package(monkeypatch):
    """Retrying the same registration must not create a second delivery or package."""
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    args = {
        "recipient_id": str(pair.single_id),
        "registration_key": str(uuid.uuid4()),
        "content": {
            "schema_version": 3,
            "body": "收入同比增长 12%，依据本方归档报告。",
            "declaration": "materials_support",
            "package": {
                "package_id": prepared["package_id"],
                "package_version": prepared["package_version"],
                "package_digest": prepared["package_digest"],
            },
            "gaps": [],
        },
    }

    first = await runtime.register_from_worker(binding.run_id, args)
    second = await runtime.register_from_worker(binding.run_id, args)
    assert second["message_id"] == first["message_id"]
    async with sessions() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkMessage)
                .where(sl.SuperLinkMessage.source_run_id == binding.run_id)
            )
            == 1
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkEvidencePackage)
                .where(sl.SuperLinkEvidencePackage.source_run_id == binding.run_id)
            )
            == 1
        )
        budget = await session.get(sl.SuperLinkPrepareBudget, binding.run_id)
    # The replay neither re-packs nor spends another attempt.
    assert budget is not None and budget.used_attempts == 1


def test_prompt_addendum_is_gated_by_advertised_version():
    from server.orchestrator import super_link_evidence_addendum

    assert super_link_evidence_addendum(0) == ""
    assert super_link_evidence_addendum(None) == ""
    text = super_link_evidence_addendum(3)
    assert "prepare_super_link_evidence" in text
    assert "二选一" in text
    assert "首次登记必须显式给出完整正文" in text


class _FakeDeliveryBridge:
    """Stands in for the parent-owned socket; records what it was advertised."""

    instances: ClassVar[list[dict]] = []

    def __init__(self, run_id, *, handoff_version=None, evidence_version=None):
        self.run_id = run_id
        self.handoff_version = handoff_version
        self.evidence_version = evidence_version
        type(self).instances.append({"evidence_version": evidence_version})

    async def start(self) -> str:
        payload = {"address": "fake", "token": "fake"}
        if self.evidence_version is not None:
            payload["evidence_version"] = self.evidence_version
        return json.dumps(payload)

    async def close(self) -> None:
        return None


async def _launch_super_link(
    monkeypatch,
    tmp_path,
    *,
    contract,
    evidence_version,
    attached=True,
    enabled=True,
    prepared_calls=None,
    captured_env=None,
):
    """Run the real dispatch path with the frozen contract row stubbed in."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from server.config import get_config
    from server.orchestrator import Orchestrator

    cfg = get_config()
    monkeypatch.setattr(cfg, "super_link_enabled", enabled)
    monkeypatch.setattr(cfg, "super_link_evidence_contract", contract)

    async def fake_prepare(run_id, expected_head=None):
        if prepared_calls is not None:
            prepared_calls.append(run_id)
        if not attached:
            return None
        context = {"handoff_version": 1}
        if evidence_version is not None:
            context["evidence_version"] = evidence_version
        return context

    monkeypatch.setattr("server.super_link.runtime.prepare", fake_prepare)
    _FakeDeliveryBridge.instances = []
    monkeypatch.setattr("server.super_link.bridge.DeliveryBridge", _FakeDeliveryBridge)
    monkeypatch.setattr("server.orchestrator.run_dir_for", lambda rid: tmp_path / rid)
    spawn = AsyncMock(
        return_value=SimpleNamespace(stdin=SimpleNamespace(), stdout=None, returncode=None, pid=1)
    )
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    monkeypatch.setattr(
        "server.orchestrator._readonly_semantic_worker_command",
        lambda command, **_kwargs: command,
    )
    monkeypatch.setattr(
        "server.orchestrator.investment_snapshot.ensure_research_bound_snapshot",
        AsyncMock(return_value=False),
    )
    orchestrator = Orchestrator()
    monkeypatch.setattr(orchestrator, "_acquire_slot", AsyncMock())
    monkeypatch.setattr(orchestrator, "_resolve_llm_env", AsyncMock(return_value=None))
    await orchestrator._launch(
        uuid.uuid4().hex,
        {
            "session_id": str(uuid.uuid4()),
            "prompt": "q",
            "turn_index": 1,
            "agent_tools": "",
            "prompt_addendum": "",
        },
    )
    argv = list(spawn.await_args.args)
    if captured_env is not None:
        captured_env.update(spawn.await_args.kwargs.get("env") or {})
    return argv, (_FakeDeliveryBridge.instances[-1] if attached else None)


def _prompt_addendum(argv: list[str]) -> str:
    """The tail actually handed to the worker, last occurrence wins."""
    return argv[len(argv) - 1 - argv[::-1].index("--prompt-addendum") + 1]


async def test_prompt_addendum_follows_the_run_frozen_version_not_the_config(monkeypatch, tmp_path):
    """A Run dispatched as v3 keeps the v3 prompt after the switch is turned off."""
    argv, bridge = await _launch_super_link(monkeypatch, tmp_path, contract=0, evidence_version=3)

    text = _prompt_addendum(argv)
    assert "证据契约（v3）" in text
    assert "prepare_super_link_evidence" in text
    assert bridge["evidence_version"] == 3


async def test_prompt_addendum_stays_legacy_when_the_run_froze_v0(monkeypatch, tmp_path):
    """Enabling v3 afterwards must not hand instructions the worker lacks tools for."""
    argv, bridge = await _launch_super_link(monkeypatch, tmp_path, contract=3, evidence_version=0)

    text = _prompt_addendum(argv)
    assert "证据契约（v3）" not in text
    assert "prepare_super_link_evidence" not in text
    assert bridge["evidence_version"] is None


async def test_plain_run_gets_no_delivery_prompt_and_no_channel(monkeypatch, tmp_path):
    """An ordinary Run sees byte-identical argv: no context, no bridge, no v3 text."""
    argv, bridge = await _launch_super_link(
        monkeypatch, tmp_path, contract=3, evidence_version=3, attached=False
    )

    assert bridge is None
    assert "--prompt-addendum" not in argv
    assert not any("证据契约" in arg for arg in argv)


async def test_omitted_declaration_defaults_to_materials_support(captured):
    out = await _register(
        {
            "recipient_id": str(uuid.uuid4()),
            "registration_key": str(uuid.uuid4()),
            "body": "claim",
            "package_id": str(uuid.uuid4()),
            "package_version": 1,
            "package_digest": "e" * 64,
        }
    )
    assert json.loads(out)["ok"] is True
    content = captured[-1][1]["content"]
    assert content["schema_version"] == 3
    assert content["declaration"] == "materials_support"


@pytest.mark.parametrize(
    "overrides",
    [
        {"package_id": "not-a-uuid"},
        {"package_version": 2},
        {"package_version": -1},
        {"package_digest": "ABC"},
        {"gaps": [{"code": [], "detail": "x"}]},
        {"gaps": [{"code": "stale_data", "detail": ""}]},
        {"gaps": [{"code": "stale_data", "detail": "x", "extra": 1}]},
        {"gaps": [{"code": "stale_data", "detail": "x"}] * 5},
    ],
)
async def test_malformed_v3_input_returns_stable_errors(captured, overrides):
    args = {
        "recipient_id": str(uuid.uuid4()),
        "registration_key": str(uuid.uuid4()),
        "body": "claim",
        "declaration": "materials_support",
        "package_id": str(uuid.uuid4()),
        "package_version": 1,
        "package_digest": "f" * 64,
    }
    args.update(overrides)
    out = await _register(args)
    payload = json.loads(out)
    assert payload["ok"] is False
    assert payload["error"].startswith("evidence_")
    assert captured == []


async def test_frozen_version_survives_a_later_disable(monkeypatch):
    from server.config import get_config

    _sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    monkeypatch.setattr(get_config(), "super_link_evidence_contract", 0)

    result = await runtime.register_from_worker(
        binding.run_id,
        {
            "recipient_id": str(pair.single_id),
            "registration_key": str(uuid.uuid4()),
            "content": {
                "schema_version": 3,
                "body": "这套 Run 在派发时已宣告 v3。",
                "declaration": "materials_support",
                "package": {
                    "package_id": prepared["package_id"],
                    "package_version": 1,
                    "package_digest": prepared["package_digest"],
                },
            },
        },
    )
    assert result["ok"] is True
