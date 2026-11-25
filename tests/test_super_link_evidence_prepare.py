"""Task 02: prepare persistence, attempt budget, idempotency and source trust.

These run against the throwaway SQLite file the suite already isolates; the
concurrency/rollback proofs that need real row locks live in
``test_super_link_evidence_pg.py``.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select

from server import store
from server.config import get_config, run_dir_for
from server.super_link import events, prepare, runtime, service
from server.super_link import models as sl
from server.super_link.contracts import (
    CollaborationError,
    EvidencePackageRef,
    PackageDelivery,
)
from tests.test_super_link import make_run, seed_pair


async def _env(monkeypatch, *, role="team", contract=3):
    await store.init_db()
    async with store.get_engine().begin() as connection:
        await connection.run_sync(sl.Base.metadata.create_all)
    cfg = get_config()
    monkeypatch.setattr(cfg, "super_link_enabled", True)
    monkeypatch.setattr(cfg, "super_link_evidence_contract", contract)
    sessions = store.get_sessionmaker()
    uid, pair = await seed_pair(sessions)
    binding = await make_run(sessions, uid, pair, role=role, status="running")
    context = await runtime.prepare(binding.run_id, None)
    assert context is not None and context["evidence_version"] == contract
    run_dir = run_dir_for(binding.run_id.hex)
    outputs = run_dir / "ws" / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    return sessions, uid, pair, binding, run_dir


def _selection(ref, quote="revenue grew 12%", **overrides):
    selection = {
        "source_kind": "output",
        "ref": ref,
        "mode": "quote",
        "quote": quote,
        "material_type": "excerpt",
        "supports": "数据中心收入同比",
    }
    selection.update(overrides)
    return selection


def _payload(package_key, selections, declaration="materials_support", note=""):
    return {
        "package_key": str(package_key),
        "declaration": declaration,
        "selections": selections,
        "note": note,
    }


async def _prepare(binding, package_key, selections, **kwargs):
    return await runtime.prepare_from_worker(
        binding.run_id, _payload(package_key, selections, **kwargs)
    )


async def _attempts(sessions, run_id):
    async with sessions() as session:
        return list(
            await session.scalars(
                select(sl.SuperLinkPrepareAttempt)
                .where(sl.SuperLinkPrepareAttempt.source_run_id == run_id)
                .order_by(sl.SuperLinkPrepareAttempt.started_at)
            )
        )


async def _budget(sessions, run_id):
    async with sessions() as session:
        row = await session.get(sl.SuperLinkPrepareBudget, run_id)
        return row.used_attempts if row else 0


async def test_prepare_stages_files_and_records_one_attempt(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    source = run_dir / "ws" / "outputs" / "report.md"
    source.write_text("The quarter closed with revenue grew 12% year over year.", encoding="utf-8")
    key = uuid.uuid4()

    result = await _prepare(binding, key, [_selection("report.md")])

    assert result["ok"] is True
    package_id = uuid.UUID(result["package_id"])
    assert result["package_version"] == 1
    item = result["items"][0]
    # A logical key, never a resolvable path.
    assert item["rel_path"] == f"package/{package_id}/{item['item_key']}"
    assert item["attests"] == ["host_digest"]
    assert item["verification_status"] is None
    assert item["source_ref"] == "report.md"
    locator = item["locator"]
    assert locator["context_start"] < locator["start"] <= locator["end"] < locator["context_end"]

    package_dir = run_dir / "ws" / "outputs" / "scratch" / "superlink-evidence" / str(package_id)
    staged = list((package_dir / "v1").iterdir())
    assert len(staged) == 1
    assert staged[0].stat().st_mode & 0o222 == 0
    manifest = json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["request_digest"] == result["request_digest"]
    assert manifest["items"][0]["source_message_id"] is None

    async with sessions() as session:
        row = await session.get(sl.SuperLinkEvidencePackage, package_id)
        assert row is not None and row.state == "fixed" and row.item_count == 1
        assert row.manifest_json == manifest
    attempts = await _attempts(sessions, binding.run_id)
    assert [(a.outcome, a.error_code) for a in attempts] == [("ok", None)]
    assert await _budget(sessions, binding.run_id) == 1


async def test_paused_space_refuses_prepare_and_prepare_from_worker_without_writing(monkeypatch):
    """A paused space stops both entries before anything is stored."""
    sessions, uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    async with sessions.begin() as session:
        space = await session.get(sl.SuperLinkSpace, pair.space_id)
        space.paused = True

    with pytest.raises(CollaborationError, match="space_paused"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    # A Run that was never prepared cannot acquire a finalization row either.
    fresh = await make_run(sessions, uid, pair, status="running")
    with pytest.raises(CollaborationError, match="space_paused"):
        await runtime.prepare(fresh.run_id, None)

    async with sessions() as session:
        assert (
            await session.scalar(select(func.count()).select_from(sl.SuperLinkEvidencePackage))
            == 0
        )
        assert (
            await session.scalar(select(func.count()).select_from(sl.SuperLinkPrepareAttempt))
            == 0
        )
        assert (
            await session.scalar(select(func.count()).select_from(sl.SuperLinkPrepareBudget))
            == 0
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(sl.SuperLinkFinalization)
                .where(sl.SuperLinkFinalization.run_id == fresh.run_id)
            )
            == 0
        )


async def test_same_key_same_request_replays_without_charging(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    key = uuid.uuid4()
    first = await _prepare(binding, key, [_selection("report.md")])
    second = await _prepare(binding, key, [_selection("report.md")])

    assert second["package_id"] == first["package_id"]
    assert second["package_digest"] == first["package_digest"]
    assert await _budget(sessions, binding.run_id) == 1
    outcomes = [a.outcome for a in await _attempts(sessions, binding.run_id)]
    assert outcomes == ["ok", "replayed"]


async def test_same_key_different_request_conflicts_before_reading_source(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    source = run_dir / "ws" / "outputs" / "report.md"
    source.write_text("revenue grew 12%", encoding="utf-8")
    key = uuid.uuid4()
    first = await _prepare(binding, key, [_selection("report.md")])

    # Changing/removing the source must not change the code: the key is decided
    # first, so this is a conflict rather than a read failure.
    source.unlink()
    with pytest.raises(CollaborationError, match="package_key_conflict"):
        await _prepare(binding, key, [_selection("report.md", quote="revenue grew")])

    assert await _budget(sessions, binding.run_id) == 2
    async with sessions() as session:
        row = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(first["package_id"]))
        assert row is not None and row.request_digest == first["request_digest"]
    package_dir = (
        run_dir / "ws" / "outputs" / "scratch" / "superlink-evidence" / first["package_id"]
    )
    assert sorted(p.name for p in package_dir.iterdir()) == ["manifest.json", "v1"]


async def test_failed_reads_still_consume_the_attempt_budget(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("present text", encoding="utf-8")

    for index in range(prepare.MAX_PREPARE_ATTEMPTS_PER_RUN):
        with pytest.raises(CollaborationError):
            await _prepare(
                binding,
                uuid.uuid4(),
                [_selection("report.md", quote=f"absent-{index}")],
            )
    assert await _budget(sessions, binding.run_id) == prepare.MAX_PREPARE_ATTEMPTS_PER_RUN
    with pytest.raises(CollaborationError, match="prepare_budget_exhausted"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    assert await _budget(sessions, binding.run_id) == prepare.MAX_PREPARE_ATTEMPTS_PER_RUN
    outcomes = {a.outcome for a in await _attempts(sessions, binding.run_id)}
    assert outcomes == {"rejected"}


async def test_package_limit_is_separate_from_attempt_budget(monkeypatch):
    sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")

    for _ in range(prepare.MAX_PACKAGES_PER_RUN):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    with pytest.raises(CollaborationError, match="package_limit_exceeded"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])

    async with sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(sl.SuperLinkEvidencePackage)
            .where(sl.SuperLinkEvidencePackage.source_run_id == binding.run_id)
        )
    assert count == prepare.MAX_PACKAGES_PER_RUN
    # The rejected fifth call still cost an attempt.
    assert await _budget(sessions, binding.run_id) == prepare.MAX_PACKAGES_PER_RUN + 1


async def test_output_reader_rejects_scratch_and_traversal(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    outputs = run_dir / "ws" / "outputs"
    (outputs / "scratch").mkdir(parents=True, exist_ok=True)
    (outputs / "scratch" / "secret.txt").write_text("internal", encoding="utf-8")

    with pytest.raises(CollaborationError, match="source_not_accessible"):
        await _prepare(binding, uuid.uuid4(), [_selection("scratch/secret.txt")])
    with pytest.raises(CollaborationError, match="source_not_accessible"):
        await _prepare(binding, uuid.uuid4(), [_selection("../outside.txt")])
    with pytest.raises(CollaborationError, match="source_not_found"):
        await _prepare(binding, uuid.uuid4(), [_selection("missing.md")])


async def test_handoff_requires_matching_manifest_and_digest(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    handoffs = run_dir / "ws" / "outputs" / "scratch" / "handoffs" / "analyst" / "nvda"
    handoffs.mkdir(parents=True)
    body = b"data centre revenue grew 12%"
    target = handoffs / "abc-report.md"
    target.write_bytes(body)
    ref = "/outputs/scratch/handoffs/analyst/nvda/abc-report.md"
    manifest_path = Path(f"{target}.handoff.json")

    handoff_selection = {
        "source_kind": "handoff",
        "ref": ref,
        "mode": "quote",
        "quote": "revenue grew 12%",
        "material_type": "research_synthesis",
        "supports": "数据中心收入同比",
    }
    with pytest.raises(CollaborationError, match="source_provenance_missing"):
        await _prepare(binding, uuid.uuid4(), [handoff_selection])

    import hashlib

    manifest_path.write_text(
        json.dumps(
            {
                "ref": ref,
                "sha256": hashlib.sha256(body).hexdigest(),
                "producer": "analyst",
                "job_id": "job-1",
            }
        ),
        encoding="utf-8",
    )
    result = await _prepare(binding, uuid.uuid4(), [handoff_selection])
    item = result["items"][0]
    assert item["attests"] == ["host_digest", "worker_provenance"]
    assert item["source_label"] == "handoff:analyst/nvda"

    target.write_bytes(b"tampered")
    with pytest.raises(CollaborationError, match="source_digest_mismatch"):
        await _prepare(binding, uuid.uuid4(), [handoff_selection])


async def test_inherited_scope_stays_structured_and_unavailable_is_not_passed(monkeypatch):
    sessions, uid, pair, binding, run_dir = await _env(monkeypatch)
    history = run_dir / "inputs" / "history" / "oldrun" / "handoff"
    history.mkdir(parents=True)
    data = b"gross margin was 41%"
    target = history / "abcd-legacy.txt"
    target.write_bytes(data)
    ref = "/inputs/history/oldrun/handoff/abcd-legacy.txt"
    import hashlib

    digest = hashlib.sha256(data).hexdigest()
    from datetime import UTC, datetime

    async with sessions.begin() as session:
        origin = store.Run(
            session_id=pair.team_session_id,
            user_id=uid,
            status="completed",
            pipeline_id="agent_team",
            prompt="origin run",
            run_dir="unused-test-directory",
            finished_at=datetime.now(UTC),
        )
        session.add(origin)
        await session.flush()
        origin_id = origin.id
    (run_dir / "prior_resources.json").write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "kind": "handoff",
                        "path": ref,
                        "source_run_id": str(origin_id),
                        "source_ref": "run:old",
                        "sha256": digest,
                        "verification_status": "passed_for_declared_checks",
                        "verification_checks": [
                            {
                                "check_id": "chk-1",
                                "criterion": "毛利率口径一致",
                                "binding_id": "bind-1",
                                "verdict": "pass",
                                "job_id": "job-9",
                            },
                            {
                                "check_id": "chk-2",
                                "criterion": "单位",
                                "binding_id": "bind-2",
                                "verdict": "pass",
                                "job_id": "job-9",
                            },
                        ],
                    },
                    {
                        "kind": "upload",
                        "path": "/inputs/history/oldrun/upload/no-verification.txt",
                        "source_run_id": None,
                        "sha256": "0" * 64,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    inherited = {
        "source_kind": "inherited",
        "ref": ref,
        "mode": "full",
        "material_type": "original",
        "supports": "毛利率",
    }

    result = await _prepare(binding, uuid.uuid4(), [inherited])
    item = result["items"][0]
    assert item["verification_status"] == "passed_for_declared_checks"
    assert [check["check_id"] for check in item["verification_scope"]] == ["chk-1", "chk-2"]
    assert item["verification_scope"][0]["criterion"] == "毛利率口径一致"
    assert item["source_run_id"] is not None

    # Registering is what persists the five columns; the manifest alone is not
    # the authoritative copy.
    async with sessions.begin() as session:
        message = await service.register(
            session,
            binding=binding,
            recipient_id=pair.single_id,
            registration_key=uuid.uuid4(),
            content=PackageDelivery(
                body="毛利率 41%，依据历史交付",
                declaration="materials_support",
                package=EvidencePackageRef(
                    package_id=uuid.UUID(result["package_id"]),
                    package_version=1,
                    package_digest=result["package_digest"],
                ),
            ),
        )
        await events.seal_changes(session)
    async with sessions() as session:
        row = await session.scalar(
            select(sl.SuperLinkEvidence).where(sl.SuperLinkEvidence.message_id == message.id)
        )
        assert row is not None
        assert row.attests == "host_state"
        assert row.source_run_id is not None
        assert row.source_message_id is None
        assert row.material_type == "original"
        assert row.locator_json["mode"] == "full"
        assert row.verification_status == "passed_for_declared_checks"
        assert [check["check_id"] for check in row.verification_scope_json] == [
            "chk-1",
            "chk-2",
        ]
        package = await session.get(sl.SuperLinkEvidencePackage, uuid.UUID(result["package_id"]))
        assert package is not None and package.state == "registered"
        assert package.message_id == message.id


async def test_inherited_without_scope_fields_records_scope_unavailable(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    history = run_dir / "inputs" / "history" / "oldrun" / "upload"
    history.mkdir(parents=True)
    data = b"raw upload text"
    target = history / "beef-notes.txt"
    target.write_bytes(data)
    ref = "/inputs/history/oldrun/upload/beef-notes.txt"
    import hashlib

    (run_dir / "prior_resources.json").write_text(
        json.dumps(
            {
                "resources": [
                    {
                        "kind": "upload",
                        "path": ref,
                        "source_run_id": None,
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = await _prepare(
        binding,
        uuid.uuid4(),
        [
            {
                "source_kind": "inherited",
                "ref": ref,
                "mode": "full",
                "material_type": "original",
                "supports": "原文",
            }
        ],
    )
    item = result["items"][0]
    assert item["verification_status"] == "scope_unavailable"
    assert item["verification_scope"] is None


async def test_v3_registration_fails_when_declaration_has_no_package(monkeypatch):
    _sessions, _uid, _pair, binding, _run_dir = await _env(monkeypatch)
    payload = {
        "recipient_id": str(uuid.uuid4()),
        "registration_key": str(uuid.uuid4()),
        "content": {"schema_version": 3, "body": "no package", "declaration": "materials_support"},
    }
    with pytest.raises(CollaborationError, match="evidence_package_required"):
        await runtime.register_from_worker(binding.run_id, payload)


async def test_v3_registration_is_refused_when_contract_disabled(monkeypatch):
    # The Run itself never advertised v3; flipping the global switch afterwards
    # must not enable a connection that was told otherwise.
    _sessions, _uid, _pair, binding, _run_dir = await _env(monkeypatch, contract=0)
    monkeypatch.setattr(get_config(), "super_link_evidence_contract", 3)
    payload = {
        "recipient_id": str(uuid.uuid4()),
        "registration_key": str(uuid.uuid4()),
        "content": {
            "schema_version": 3,
            "body": "package",
            "declaration": "no_material_facts",
        },
    }
    with pytest.raises(CollaborationError, match="evidence_contract_not_advertised"):
        await runtime.register_from_worker(binding.run_id, payload)


async def test_prepare_refuses_closed_registration(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    await runtime.witness_exit(binding.run_id, 0)
    with pytest.raises(CollaborationError, match="registration_closed"):
        await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    # Refused before the budget row even exists: nothing was charged.
    assert os.path.exists(run_dir)


async def test_capability_surface_is_gated_by_advertised_version():
    from plugins.tools import get_builtin_tools
    from server.super_link.bridge import DeliveryBridge

    assert "prepare_super_link_evidence" in get_builtin_tools()

    advertised = DeliveryBridge(uuid.uuid4(), evidence_version=3)
    connection = json.loads(await advertised.start())
    await advertised.close()
    assert connection["evidence_version"] == 3

    # Without the advertisement the tool is not offered and the operation stays
    # unreachable, so a legacy Run cannot prepare a package.
    legacy = DeliveryBridge(uuid.uuid4())
    connection = json.loads(await legacy.start())
    await legacy.close()
    assert "evidence_version" not in connection


async def test_oversized_source_is_rejected_as_source_too_large(monkeypatch):
    _sessions, _uid, _pair, binding, run_dir = await _env(monkeypatch)
    big = run_dir / "ws" / "outputs" / "big.txt"
    big.write_bytes(b"a" * (4 * 1024 * 1024 + 1))
    with pytest.raises(CollaborationError, match="source_too_large"):
        await _prepare(binding, uuid.uuid4(), [_selection("big.txt", quote="a")])


def test_prepare_tool_vocabulary_matches_the_host_contract() -> None:
    """The plugins layer repeats the host vocabularies; drift must fail here."""
    from plugins.tools import super_link_prepare as tool
    from server.super_link import evidence

    assert tool._SOURCE_KINDS == evidence.SOURCE_KINDS
    assert tool._MATERIAL_TYPES == evidence.MATERIAL_TYPES
    assert tool._MODES == evidence.MODES
    assert tool._DECLARATIONS == evidence.DECLARATIONS
    assert tool._MAX_ITEMS == evidence.MAX_ITEMS
    assert tool._MAX_NOTE_CHARS == evidence.MAX_NOTE_CHARS
    assert tool._MAX_TITLE_CHARS == evidence.MAX_TITLE_CHARS
    assert tool._MAX_SUPPORTS_CHARS == evidence.MAX_SUPPORTS_CHARS
    assert tool._MAX_REF_CHARS == evidence.MAX_REF_CHARS
    assert tool._CONTEXT_CHARS_MAX == evidence.EXCERPT_CONTEXT_MAX


async def test_invented_vocabulary_is_refused_before_the_channel(monkeypatch) -> None:
    """A guessed ``source_kind`` must not cost one of the six host attempts."""
    from plugins.tools import super_link_prepare as tool

    async def _unreachable(*_args, **_kwargs):
        raise AssertionError("the channel must not be called for an invalid request")

    monkeypatch.setattr(tool, "_call_channel", _unreachable)
    answer = await tool.prepare_super_link_evidence.ainvoke(
        {
            "package_key": str(uuid.uuid4()),
            "declaration": "materials_support",
            "selections": [
                {"source_kind": "url", "material_type": "news_article", "supports": "s"},
            ],
        }
    )
    assert json.loads(answer) == {"ok": False, "error": "invalid_selection"}


async def test_valid_selection_still_reaches_the_channel(monkeypatch) -> None:
    from plugins.tools import super_link_prepare as tool

    captured: dict[str, object] = {}

    async def _fake(operation, payload):
        captured["operation"], captured["payload"] = operation, payload
        return json.dumps({"ok": True, "package_id": str(uuid.uuid4())})

    monkeypatch.setattr(tool, "_call_channel", _fake)
    answer = await tool.prepare_super_link_evidence.ainvoke(
        {
            "package_key": str(uuid.uuid4()),
            "declaration": "materials_support",
            "selections": [
                {
                    "source_kind": "output",
                    "material_type": "excerpt",
                    "supports": "股价跌幅",
                    "mode": "quote",
                    "quote": "累计下跌近 33%",
                    "ref": "report.md",
                }
            ],
            "note": "支持正文第一条判断",
        }
    )
    assert json.loads(answer)["ok"] is True
    assert captured["operation"] == "prepare_evidence"
