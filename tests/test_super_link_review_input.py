"""Task 04, first slice: review input carries time, provenance and structured gaps.

The reviewer must see the full body once, a bounded evidence set with its
provenance, the host clock, and — on a revision — only the previous verdict and
its gaps. Nothing here is an end-to-end review run; the inspector is scripted.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from server.super_link import events, management, review_input, runtime, service
from server.super_link import models as sl
from server.super_link.coordination import (
    Inspection,
    _revision_inspection,
    inspect_delivery,
    issue_identity,
    normalise_subject,
    with_fallback_issue,
)
from tests.test_super_link_evidence_prepare import _env, _prepare, _selection
from tests.test_super_link_evidence_register_tool import _settle_run


def _issue(**overrides):
    payload = {
        "category": "material_missing",
        "subject": "毛利率口径的原始报表",
        "statement": "正文给出 41% 毛利率，但未附任何可核对的报表或口径说明。",
        "closure": "附上含毛利率口径的原始报表片段，或删去该数字。",
    }
    payload.update(overrides)
    return payload


# — 结构化缺口 ————————————————————————————————————————————————


def test_structured_issues_parse_and_get_stable_ids():
    result = Inspection.model_validate(
        {"verdict": "block", "explanation": "缺材料", "issues": [_issue()]}
    )

    issue = result.issues[0]
    assert issue.category == "material_missing"
    assert issue.blocking is True
    # Identity survives formatting-only edits but not a rename.
    assert issue.issue_id == issue_identity("material_missing", "  毛利率口径的原始报表 ")
    assert issue.issue_id != issue_identity("material_missing", "毛利率口径的原始报表（二）")
    assert len(issue.issue_id) == 16


def test_unknown_category_and_extra_fields_are_rejected():
    with pytest.raises(ValueError):
        Inspection.model_validate(
            {"verdict": "block", "explanation": "x", "issues": [_issue(category="made_up")]}
        )
    with pytest.raises(ValueError):
        Inspection.model_validate(
            {"verdict": "block", "explanation": "x", "issues": [{**_issue(), "severity": 3}]}
        )


def test_legacy_verdict_without_issues_still_parses():
    """E17: an older reviewer that only knows verdict + explanation keeps working."""
    result = Inspection.model_validate({"verdict": "pass", "explanation": "材料与正文一致"})
    assert result.issues == []


def test_blocking_verdict_without_issues_gets_one_host_issue():
    result = with_fallback_issue(
        Inspection.model_validate({"verdict": "block", "explanation": "  缺少  原始报表 "})
    )

    assert len(result.issues) == 1
    issue = result.issues[0]
    assert issue.category == "claim_unsupported"
    assert issue.subject == "缺少 原始报表"
    assert issue.closure
    # Passing verdicts never invent a gap.
    passing = with_fallback_issue(
        Inspection.model_validate({"verdict": "caveat", "explanation": "范围有限"})
    )
    assert passing.issues == []


def test_subject_normalisation_keeps_non_ascii_case():
    assert normalise_subject("  A  B\tC ") == "a b c"
    # Only ASCII is lowercased; Chinese and accented letters keep their code points.
    assert normalise_subject("毛利率É") == "毛利率É"


def test_revision_carries_only_the_previous_verdict_and_gaps():
    prior = SimpleNamespace(
        verdict="block",
        issues_json=[
            {
                "category": "material_missing",
                "subject": "毛利率口径的原始报表",
                "closure": "附报表",
                "state": "open",
            }
        ],
    )

    revision = _revision_inspection(prior)

    assert revision["verdict"] == "block"
    assert revision["issues"][0]["issue_id"] == issue_identity(
        "material_missing", "毛利率口径的原始报表"
    )
    assert revision["issues"][0]["state"] == "open"
    # The previous body must never travel with the revision (E23).
    assert "content" not in revision


# — 审核 envelope ————————————————————————————————————————————


async def test_review_envelope_carries_clock_contract_and_provenance(monkeypatch):
    sessions, _uid, pair, binding, run_dir = await _env(monkeypatch)
    (run_dir / "ws" / "outputs" / "report.md").write_text("revenue grew 12%", encoding="utf-8")
    prepared = await _prepare(binding, uuid.uuid4(), [_selection("report.md")])
    registered = await runtime.register_from_worker(
        binding.run_id,
        {
            "recipient_id": str(pair.single_id),
            "registration_key": str(uuid.uuid4()),
            "content": {
                "schema_version": 3,
                "body": "毛利率 41%，依据本方归档报告。",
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
    message_id = uuid.UUID(registered["message_id"])

    # Review only accepts a delivered message: publish and receive it for real.
    await _settle_run(sessions, binding)
    async with sessions.begin() as session:
        await service.publish(session, binding=binding, message_id=message_id)
        await events.seal_changes(session)
    async with sessions.begin() as session:
        await service.receive(session, message_id)
        await events.seal_changes(session)

    captured: list[dict] = []

    async def inspector(envelope):
        captured.append(envelope)
        return {
            "verdict": "block",
            "explanation": "正文的毛利率缺少可核对的原始报表。",
        }

    await inspect_delivery(message_id, inspector, reviewer="scripted")

    assert len(captured) == 1
    envelope = captured[0]
    assert envelope["host_clock"].endswith("Z")
    assert envelope["evidence_contract"] == "v3"
    assert "revision_of" not in envelope
    assert envelope["content"]["body"] == "毛利率 41%，依据本方归档报告。"

    item = envelope["evidence"][0]
    assert item["name"].startswith("package/")
    for key in (
        "sha256",
        "text",
        "source_kind",
        "attests",
        "source_message_id",
        "source_run_id",
        "verification_status",
        "verification_scope",
        "collected_at",
        "source_time",
        "source_time_unknown",
        "supports",
    ):
        assert key in item

    async with sessions() as session:
        row = await session.get(sl.SuperLinkReview, message_id)
        assert row.verdict == "block"
        assert row.host_clock_at is not None
        # No structured gap from the reviewer -> one host-owned, actionable gap.
        assert len(row.issues_json) == 1
        assert row.issues_json[0]["category"] == "claim_unsupported"
        assert row.issues_json[0]["state"] == "open"
        assert len(row.issues_json[0]["issue_id"]) == 16

    # The projection carries the same tags and legend the reviewer read.
    async with sessions() as session:
        stored = await session.get(sl.SuperLinkMessage, message_id)
        status = await management.delivery_status(session, stored)

    assert status["evidence"]["contract"] == "v3"
    assert status["evidence"]["legend"] == review_input.EVIDENCE_LEGEND
    projected = status["evidence"]["items"][0]
    for key in (
        "attests",
        "source_message_id",
        "source_run_id",
        "verification_status",
        "verification_scope",
        "material_type",
        "source_kind",
        "locator",
        "supports",
    ):
        assert key in projected
    assert isinstance(projected["attests"], list) and "host_digest" in projected["attests"]
    # Nothing is collapsed into "verified", and the bound text stays out of the
    # status payload (SSE frames carry it; text is read via the detail path).
    assert "verified" not in projected
    assert "text" not in projected


# — 审核提示词 legend（E31）————————————————————————————————————


def test_the_prompt_carries_the_fixed_attestation_legend():
    prompt = review_input.SYSTEM_PROMPT

    # Resident in the system message: every review sends and measures it, so a
    # shorter user payload cannot drop the legend.
    assert review_input.request_messages({})[0]["content"] == prompt
    for tag in ("host_digest", "host_state", "worker_provenance", "tool_receipt"):
        assert tag in prompt
    # Verifying bytes, provenance or a receipt is never "the fact is confirmed".
    assert "不等于外部事实已核实" in prompt
    assert "verification_status=not_assessed" in prompt
    # A historical check only holds inside the checks it lists.
    assert "check/版本" in prompt
    # The JSON-only response contract survives the legend.
    assert "只返回 JSON" in prompt


def test_the_prompt_requires_stating_coverage_and_unverified_parts():
    prompt = review_input.SYSTEM_PROMPT

    assert review_input.COVERAGE_INSTRUCTION in prompt
    assert "实际收到了哪些材料" in prompt
    assert "没有覆盖" in prompt
    # An excerpt is not the document it came from.
    assert "不得把结论表述为全篇已核实" in prompt
