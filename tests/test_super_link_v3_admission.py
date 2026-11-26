"""A reviewed v3 package must reach the Single queue, not exhaust admission."""

import asyncio
import hashlib
import json
import uuid

import pytest
from sqlalchemy import func, select

from plugins.tools.super_link import exchange_channel
from server import store
from server.config import run_dir_for
from server.super_link import coordination, events, management, runtime, service, worker
from server.super_link import models as sl
from server.super_link.bridge import DeliveryBridge
from tests.test_super_link import make_run
from tests.test_super_link_evidence_prepare import _env, _prepare, _selection
from tests.test_super_link_evidence_register_tool import _settle_run


@pytest.mark.parametrize("verdict", ["pass", "caveat"])
@pytest.mark.parametrize("recover_held", [False, True])
async def test_reviewed_v3_package_is_admitted_once_to_single(monkeypatch, verdict, recover_held):
    sessions, uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    package = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    content = {
        "schema_version": 3,
        "body": "核对报告中的收入增长数据，并报告结果。",
        "requests_execution": True,
        "declaration": "materials_support",
        "package": {
            key: package[key] for key in ("package_id", "package_version", "package_digest")
        },
        "gaps": [],
    }
    registered = await runtime.register_from_worker(
        binding.run_id,
        {
            "recipient_id": str(pair.single_id),
            "registration_key": str(uuid.uuid4()),
            "content": content,
        },
    )
    mid = uuid.UUID(registered["message_id"])
    await _settle_run(sessions, binding)
    async with sessions.begin() as session:
        await service.publish(session, binding=binding, message_id=mid)
        await events.seal_changes(session)
    async with sessions.begin() as session:
        await service.receive(session, mid)
        await events.seal_changes(session)

    async def inspector(envelope):
        assert envelope["content"] == content
        return {"verdict": verdict, "explanation": "Scripted review permits follow-up."}

    await coordination.inspect_delivery(mid, inspector, reviewer="scripted")
    if recover_held:
        # Recreate the incident's persisted retry state without triggering a new
        # research Run or a second review, then use the real recovery operation.
        async with sessions.begin() as session:
            review = await session.get(sl.SuperLinkReview, mid)
            review.admission_attempts = review.admission_limit = 3
            review.admission_error = "admission_failed"
            review.admission_held = True
        request = management.RecoveryRequest(
            action="admission_retry",
            target_id=mid,
            idempotency_key=uuid.uuid4(),
            reason="Serialization fix loaded; retry only admission.",
        )
        result = await management.recover(uid, pair.space_id, request)
        assert result["outcome"] == "admission_scheduled"
        assert await management.recover(uid, pair.space_id, request) == result
    # Exercise the periodic lane too: it used to hide UUID serialization errors
    # as admission_failed, eventually holding a valid, reviewed delivery.
    await worker.admit_reviewed()
    async with sessions() as session:
        review = await session.get(sl.SuperLinkReview, mid)
        assert review.admission_error is None
        execution = await session.get(sl.SuperLinkExecution, mid)
        assert execution is not None
        rid = execution.run_id
        run = await session.get(store.Run, rid)
        peer = await session.get(sl.SuperLinkParticipant, pair.single_id)
        assert run.session_id == peer.session_id
        assert run.pipeline_id == "stateful-react-agent"
        assert run.status == "queued"
        envelope = json.loads(run.prompt.split("\n", 1)[1])
        assert envelope["content"] == content
        assert envelope["evidence"][0]["text"] == "revenue grew 12%"
        assert envelope["inspection"]["verdict"] == verdict
        obligation = await session.get(sl.SuperLinkHandoff, rid)
        assert obligation.expected_relation == "reply"
        assert obligation.source_message_id == mid

    await worker.admit_reviewed()
    assert await coordination.accept_delivery(mid) == rid
    async with sessions() as session:
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkExecution)) == 1
        assert await session.scalar(select(func.count()).select_from(store.RunDispatch)) == 1
        assert await session.scalar(select(func.count()).select_from(store.Run)) == 2

    await _complete_single_and_read_reply(sessions, uid, pair, binding, rid, mid)


async def _complete_single_and_read_reply(sessions, uid, pair, team_binding, rid, parent_id):
    """Script the Worker output; exercise real host and socket boundaries.

    This is not a model/Worker-process test. In particular, continuity and exit
    are test fixtures, while prepare/register/finalize/review/inbox run for real.
    """
    context = await runtime.prepare(rid, None)
    assert context["evidence_version"] == 3 and context["handoff_version"] == 1
    async with sessions.begin() as session:
        run = await session.get(store.Run, rid)
        run.status = "running"
        native = '{"scripted":"single worker continuity"}'
        session.add(
            store.RunContextSource(
                run_id=rid,
                session_id=run.session_id,
                pipeline_id=run.pipeline_id,
                native_payload=native,
                native_sha256=hashlib.sha256(native.encode()).hexdigest(),
            )
        )
        single = await runtime.binding_for(session, rid)
    outputs = run_dir_for(rid.hex) / "ws" / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "check.md").write_text("revenue grew 12%", encoding="utf-8")
    bridge = DeliveryBridge(rid, handoff_version=1, evidence_version=3)
    connection = json.loads(await bridge.start())
    try:
        prepared = json.loads(
            await exchange_channel(
                connection,
                "prepare_evidence",
                {
                    "package_key": str(uuid.uuid4()),
                    "declaration": "materials_support",
                    "selections": [_selection("check.md")],
                },
            )
        )
        assert prepared["ok"] is True
        reply_content = {
            "schema_version": 3,
            "body": "已完成指定核对；这是脚本化测试结果，不代表实际模型核验。",
            "requests_execution": False,
            "declaration": "materials_support",
            "package": {
                key: prepared[key] for key in ("package_id", "package_version", "package_digest")
            },
            "gaps": [],
        }
        payload = {
            "recipient_id": str(pair.team_id),
            "registration_key": str(uuid.uuid4()),
            "in_reply_to": str(parent_id),
            "content": reply_content,
        }
        result = json.loads(await exchange_channel(connection, "register", payload))
        assert result["ok"] is True
        assert result["handoff"]["outcome"] == "registered"
        replay = json.loads(await exchange_channel(connection, "register", payload))
        assert replay["message_id"] == result["message_id"]
    finally:
        await bridge.close()
    reply_id = uuid.UUID(result["message_id"])
    await _settle_run(sessions, single)
    assert await runtime.finalize(rid) is True
    assert await runtime.finalize(rid) is True
    async with sessions.begin() as session:
        reply = await session.get(sl.SuperLinkMessage, reply_id)
        assert reply.state == "published" and reply.in_reply_to == parent_id
        assert (await session.get(sl.SuperLinkFinalization, rid)).state == "ready"
        assert (await session.get(sl.SuperLinkHandoff, rid)).outcome == "registered"
        assert await session.get(sl.SuperLinkOutbox, reply_id) is not None
        await service.receive(session, reply_id)
        await events.seal_changes(session)

    async def inspect_reply(envelope):
        assert envelope["content"] == reply_content
        return {"verdict": "caveat", "explanation": "Scripted reply review."}

    await coordination.inspect_delivery(reply_id, inspect_reply, reviewer="scripted")
    await worker.admit_reviewed()
    async with sessions() as session:
        # A final reply is informational; it must not automatically start a loop.
        assert await session.scalar(select(func.count()).select_from(sl.SuperLinkExecution)) == 1
        assert await session.scalar(select(func.count()).select_from(store.Run)) == 2

    # A later Team Run can read the reviewed reply over the actual JSON socket.
    followup = await make_run(sessions, uid, pair, role="team", status="running")
    context = await runtime.prepare(followup.run_id, team_binding.run_id)
    assert context["informational_inbox"]["count"] == 1
    bridge = DeliveryBridge(followup.run_id, evidence_version=3)
    connection = json.loads(await bridge.start())
    try:
        raw = await asyncio.wait_for(
            exchange_channel(connection, "read_inbox", {"message_id": str(reply_id)}), 5
        )
        received = json.loads(raw)
        assert received["ok"] is True
        assert received["items"][0]["content"] == reply_content
        assert received["items"][0]["evidence"][0]["text"] == "revenue grew 12%"
    finally:
        await bridge.close()
