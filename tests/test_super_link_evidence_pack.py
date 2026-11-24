"""L1 cases for the host-side evidence packer (no database, real bytes)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest

from server.super_link import evidence as ev
from server.super_link.contracts import CollaborationError

STAMP = datetime(2026, 11, 24, 9, 12, 33, tzinfo=UTC)
PKG = "11111111-1111-1111-1111-111111111111"
REF = "/outputs/scratch/handoffs/analyst/nvda/abc-report.md"
SOURCE = "财报显示并未实现收入增长，仅为预测。"


def _selection(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "source_kind": "handoff",
        "ref": REF,
        "mode": "quote",
        "quote": "收入增长",
        "material_type": "excerpt",
        "supports": "数据中心收入同比",
        "source_time": "unknown",
    }
    base.update(overrides)
    return base


def _material(selection: dict[str, Any], text: str, **kwargs: Any) -> ev.SourceMaterial:
    data = text.encode("utf-8")
    defaults: dict[str, Any] = {
        "ref": selection["ref"],
        "label": "handoff:analyst/nvda",
        "data": data,
        "attests": ("host_digest", "worker_provenance"),
        "source_sha256": hashlib.sha256(data).hexdigest(),
    }
    defaults.update(kwargs)
    return ev.SourceMaterial(**defaults)


def _reader(texts: dict[str, str]) -> Any:
    def read(selection: dict[str, Any]) -> ev.SourceMaterial:
        return _material(selection, texts[selection["ref"]])

    return read


def _pack(selections: list[dict[str, Any]], texts: dict[str, str]) -> ev.PackedPackage:
    return ev.pack(
        package_key=PKG,
        declaration="materials_support",
        note="",
        selections=selections,
        reader=_reader(texts),
        collected_at=STAMP,
    )


# --- 请求摘要：只比请求意图 ---------------------------------------------------


def test_digest_is_stable_and_excludes_generated_fields() -> None:
    canonical = ev.canonical_request(
        declaration="materials_support", note=" 用途 ", selections=[_selection()]
    )
    assert ev.request_digest(canonical) == ev.request_digest(canonical)
    assert "sha256" not in canonical
    assert "collected_at" not in canonical


def test_canonicalization_equivalences() -> None:
    def digest(selection: dict[str, Any], note: str = "") -> str:
        return ev.request_digest(
            ev.canonical_request(declaration="materials_support", note=note, selections=[selection])
        )

    assert digest(_selection()) == digest(
        _selection(mode="quote", context_chars=ev.EXCERPT_CONTEXT_DEFAULT)
    )
    assert digest(_selection(), note="用途") == digest(_selection(), note="  用途 ")
    handoff_default = {k: v for k, v in _selection().items() if k != "material_type"}
    assert digest(handoff_default) == digest(_selection(material_type="research_synthesis"))
    assert digest(_selection(supports="数据中心   收入同比")) == digest(
        _selection(supports="数据中心 收入同比")
    )


def test_occurrence_omitted_differs_from_explicit_zero() -> None:
    omitted = ev.canonical_request(
        declaration="materials_support", note="", selections=[_selection()]
    )
    explicit = ev.canonical_request(
        declaration="materials_support", note="", selections=[_selection(occurrence=0)]
    )
    assert omitted["selections"][0]["occurrence"] is None
    assert explicit["selections"][0]["occurrence"] == 0
    assert ev.request_digest(omitted) != ev.request_digest(explicit)


def test_ref_quote_and_order_are_significant() -> None:
    def digest(*selections: dict[str, Any]) -> str:
        return ev.request_digest(
            ev.canonical_request(
                declaration="materials_support", note="", selections=list(selections)
            )
        )

    second = _selection(ref="/outputs/scratch/handoffs/analyst/nvda/def-report.md")
    assert digest(_selection()) != digest(_selection(ref=REF + " "))
    assert digest(_selection()) != digest(_selection(quote="收入增长 "))
    assert digest(_selection(), second) != digest(second, _selection())


# --- 摘录定位 ---------------------------------------------------------------


def test_omitted_occurrence_rejects_ambiguous_quote() -> None:
    with pytest.raises(CollaborationError) as exc:
        ev.locate("收入同比 收入同比", ev.normalize_selection(_selection(quote="收入同比")))
    assert str(exc.value) == "excerpt_ambiguous"


def test_overlapping_matches_count_towards_ambiguity() -> None:
    omitted = ev.normalize_selection(_selection(quote="aa"))
    with pytest.raises(CollaborationError) as exc:
        ev.locate("aaa", omitted)
    assert str(exc.value) == "excerpt_ambiguous"

    second = ev.normalize_selection(_selection(quote="aa", occurrence=1))
    assert ev.locate("aaa", second) == (1, 3)


def test_explicit_occurrence_selects_that_match() -> None:
    selection = ev.normalize_selection(_selection(quote="收入同比", occurrence=1))
    assert ev.locate("收入同比 收入同比", selection) == (5, 9)


def test_occurrence_out_of_range_and_missing_quote() -> None:
    selection = ev.normalize_selection(_selection(quote="收入同比", occurrence=3))
    with pytest.raises(CollaborationError) as exc:
        ev.locate("收入同比", selection)
    assert str(exc.value) == "excerpt_not_found"
    with pytest.raises(CollaborationError) as exc:
        ev.locate("收入同比", ev.normalize_selection(_selection(quote="毛利率")))
    assert str(exc.value) == "excerpt_not_found"


# --- 上下文必须进入包内 -------------------------------------------------------


def test_stored_item_keeps_negation_around_the_quote() -> None:
    package = _pack([_selection()], {REF: SOURCE})
    item = package.items[0]
    stored = item.data.decode("utf-8")
    assert "收入增长" in stored
    assert "并未" in stored and "仅为预测" in stored
    assert item.meta["chars"] == len(stored)
    assert item.meta["sha256"] == hashlib.sha256(item.data).hexdigest()
    locator = item.meta["locator"]
    assert locator["start"] != locator["context_start"]
    # The whole source fits the default window, so the window is the source.
    assert locator["context_start"] == 0
    assert locator["context_end"] == len(SOURCE.encode())


def test_zero_context_keeps_only_the_quote() -> None:
    package = _pack([_selection(context_chars=0)], {REF: SOURCE})
    item = package.items[0]
    assert item.data.decode("utf-8") == "收入增长"
    assert item.meta["locator"]["context_start"] == item.meta["locator"]["start"]
    assert item.meta["locator"]["context_end"] == item.meta["locator"]["end"]


def test_context_change_changes_digest() -> None:
    wide = _pack([_selection(context_chars=ev.EXCERPT_CONTEXT_MAX)], {REF: SOURCE})
    narrow = _pack([_selection(context_chars=0)], {REF: SOURCE})
    assert wide.items[0].meta["sha256"] != narrow.items[0].meta["sha256"]
    assert wide.request_digest != narrow.request_digest


# --- 去重与项身份 -----------------------------------------------------------


def test_different_excerpts_from_one_source_are_allowed() -> None:
    text = "收入增长 与 毛利率下降 并存。"
    package = _pack(
        [
            _selection(quote="收入增长"),
            _selection(quote="毛利率下降", supports="毛利率下降"),
        ],
        {REF: text},
    )
    assert len(package.items) == 2
    assert package.items[0].item_key != package.items[1].item_key
    assert package.items[0].meta["source_message_id"] is None


def test_inbox_items_differ_by_message_id() -> None:
    first = "22222222-2222-2222-2222-222222222222"
    second = "33333333-3333-3333-3333-333333333333"

    def reader(selection: dict[str, Any]) -> ev.SourceMaterial:
        # Both deliveries resolve to their own frozen body; ref stays empty for both.
        return _material(_selection(), SOURCE, ref=None, attests=("host_state",))

    package = ev.pack(
        package_key=PKG,
        declaration="materials_support",
        note="",
        selections=[
            _selection(source_kind="inbox", ref=None, message_id=first, mode="full"),
            _selection(source_kind="inbox", ref=None, message_id=second, mode="full"),
        ],
        reader=reader,
        collected_at=STAMP,
    )
    assert len(package.items) == 2
    # An inbox item's ref is empty, so the delivery id is the only way back.
    assert [item.meta["source_message_id"] for item in package.items] == [first, second]
    assert package.items[0].item_key != package.items[1].item_key


def test_exact_repeat_is_rejected() -> None:
    with pytest.raises(CollaborationError) as exc:
        _pack([_selection(), _selection()], {REF: SOURCE})
    assert str(exc.value) == "invalid_selection"


# --- 输入校验与稳定错误码 -----------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"source_kind": []},
        {"source_kind": "handoff", "material_type": []},
        {"source_kind": "handoff", "mode": []},
        {"source_kind": "handoff", "occurrence": "0"},
        {"source_kind": "handoff", "context_chars": -1},
        {"source_kind": "handoff", "quote": ""},
        {"source_kind": "inbox"},
    ],
)
def test_bad_shapes_raise_business_errors(bad: dict[str, Any]) -> None:
    raw = _selection()
    raw.update(bad)
    with pytest.raises(CollaborationError) as exc:
        ev.normalize_selection(raw)
    assert str(exc.value) == "invalid_selection"
    assert not isinstance(exc.value, TypeError)


def test_pack_rejects_bad_digest_and_ref_mismatch() -> None:
    def tampered(selection: dict[str, Any]) -> ev.SourceMaterial:
        return _material(selection, SOURCE, source_sha256="0" * 64)

    with pytest.raises(CollaborationError) as exc:
        ev.pack(
            package_key=PKG,
            declaration="materials_support",
            note="",
            selections=[_selection()],
            reader=tampered,
            collected_at=STAMP,
        )
    assert str(exc.value) == "source_digest_mismatch"

    with pytest.raises(CollaborationError) as exc:
        ev.pack(
            package_key=PKG,
            declaration="materials_support",
            note="",
            selections=[_selection()],
            reader=lambda selection: _material(selection, SOURCE, ref="/other"),
            collected_at=STAMP,
        )
    assert str(exc.value) == "source_provenance_mismatch"


def test_non_utf8_uses_source_error_code() -> None:
    raw = b"\xff\xfe"
    material = ev.SourceMaterial(
        ref=REF,
        label="handoff:analyst/nvda",
        data=raw,
        attests=("host_digest",),
        source_sha256=hashlib.sha256(raw).hexdigest(),
    )
    with pytest.raises(CollaborationError) as exc:
        ev.build_item(index=0, selection=ev.normalize_selection(_selection()), material=material)
    assert str(exc.value) == "source_not_utf8"


def test_item_and_package_limits_keep_distinct_codes() -> None:
    big = "长" * (ev.MAX_ITEM_BYTES // 3 + 1)
    with pytest.raises(CollaborationError) as exc:
        _pack([_selection(mode="full")], {REF: big})
    assert str(exc.value) == "source_too_large"

    too_wide = "宽" * (ev.MAX_ITEM_BYTES // 3 + 1)
    nested = _selection(mode="quote", quote=too_wide, context_chars=0)
    with pytest.raises(CollaborationError) as exc:
        _pack([nested], {REF: too_wide + "x" * 10})
    assert str(exc.value) == "item_too_large"


def test_package_byte_budget_is_enforced_across_items() -> None:
    # 3 x 20_000 CJK chars = 60_000 bytes each: chars stay under their cap
    # (60_000 < 64_000) while bytes cross 128_000, so only the byte branch can fire.
    chunk = "长" * 20_000
    refs = ["/outputs/a.txt", "/outputs/b.txt", "/outputs/c.txt"]
    selections = [_selection(ref=ref, mode="full", context_chars=0) for ref in refs]
    with pytest.raises(CollaborationError) as exc:
        _pack(selections, {ref: chunk for ref in refs})
    assert str(exc.value) == "evidence_budget_exceeded"


def test_package_char_budget_is_enforced_across_items() -> None:
    # 2 x 32_001 chars: 64_002 chars over the cap while only 64_002 bytes (under 128_000).
    chunk = "a" * (ev.MAX_PACKAGE_CHARS // 2 + 1)
    refs = ["/outputs/a.txt", "/outputs/b.txt"]
    selections = [_selection(ref=ref, mode="full", context_chars=0) for ref in refs]
    with pytest.raises(CollaborationError) as exc:
        _pack(selections, {ref: chunk for ref in refs})
    assert str(exc.value) == "evidence_chars_exceeded"


def test_too_many_items_uses_items_code() -> None:
    with pytest.raises(CollaborationError) as exc:
        ev.canonical_request(
            declaration="materials_support",
            note="",
            selections=[_selection(quote=f"引用{i}") for i in range(ev.MAX_ITEMS + 1)],
        )
    assert str(exc.value) == "evidence_items_exceeded"


def test_verification_scope_rules_for_inherited_material() -> None:
    selection = ev.normalize_selection(_selection(source_kind="inherited", ref="/inputs/history/a"))
    missing_scope = _material(
        selection,
        SOURCE,
        attests=("host_state",),
        source_run_id="22222222-2222-2222-2222-222222222222",
        verification_status="passed_for_declared_checks",
    )
    with pytest.raises(CollaborationError) as exc:
        ev.build_item(index=0, selection=selection, material=missing_scope)
    assert str(exc.value) == "source_provenance_invalid"

    unscoped = _material(
        selection,
        SOURCE,
        attests=("host_state",),
        source_run_id="22222222-2222-2222-2222-222222222222",
        verification_status="scope_unavailable",
    )
    item = ev.build_item(index=0, selection=selection, material=unscoped)
    assert item.meta["verification_status"] == "scope_unavailable"
    assert item.meta["source_run_id"] == "22222222-2222-2222-2222-222222222222"


def test_verification_scope_keeps_structured_checks() -> None:
    raw = _selection(source_kind="inherited", ref="/inputs/history/a")
    checks = (
        ev.VerificationCheck(
            check_id="chk-1",
            criterion="营收同比口径一致",
            binding_id="bind-1",
            verdict="pass",
            job_id="job-9",
        ),
        ev.VerificationCheck(
            check_id="chk-2",
            criterion="毛利率单位",
            binding_id="bind-2",
            verdict="unchecked",
            job_id="",
        ),
    )
    material = _material(
        raw,
        SOURCE,
        attests=("host_state",),
        source_run_id="22222222-2222-2222-2222-222222222222",
        verification_status="partial",
        verification_scope=checks,
    )
    package = ev.pack(
        package_key=PKG,
        declaration="materials_support",
        note="",
        selections=[raw],
        reader=lambda selection: material,
        collected_at=STAMP,
    )
    stored = package.manifest["items"][0]["verification_scope"]
    assert stored == [check.as_dict() for check in checks]
    # Serialising and reloading must not drop or rename any check field.
    assert json.loads(json.dumps(package.manifest))["items"][0]["verification_scope"] == stored
    assert set(stored[0]) == {"check_id", "criterion", "binding_id", "verdict", "job_id"}
    assert package.manifest["items"][0]["source_message_id"] is None
