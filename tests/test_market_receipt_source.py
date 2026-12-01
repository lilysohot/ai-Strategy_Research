"""F01: ``market_receipt`` reads this Run's host-written mref/wref receipts.

Pure reader tests: a temporary run tree, no database, no model, no network.
The focus is the refusal surface - wrong prefix/tool pairing, tampering, a
foreign Run's ref, a path-shaped ref, and the two time rules (``as_of`` only,
never a file mtime or a range endpoint).
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest

from server.super_link.contracts import CollaborationError
from server.super_link.evidence import build_item, normalize_selection
from server.super_link.sources import RunTrees, SourceState, read_source


def _ref(prefix: str = "mref") -> str:
    return f"{prefix}:{uuid.uuid4().hex}"


def _receipt_path(run_dir: Path, ref: str) -> Path:
    folder = run_dir / "run" / "market"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{ref.split(':', 1)[1]}.json"


def _write_receipt(
    run_dir: Path,
    ref: str,
    *,
    tool: Any = "market_quote",
    result: dict[str, Any] | None = None,
    as_of: str | None = "2026-11-27T10:00:00+08:00",
    tamper_result: bool = False,
    tamper_digest: bool = False,
) -> dict[str, Any]:
    payload = (
        result
        if result is not None
        else {
            "ok": True,
            "symbols": ["000001.SZ"],
            "last_price": 41.79,
            "retrieved_at": as_of,
        }
    )
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    stored = dict(payload)
    if tamper_result:
        stored["last_price"] = 99.99
    receipt = {
        "ref": ref,
        "tool": tool,
        "symbols": ["000001.SZ"],
        "as_of": as_of,
        "sha256": hashlib.sha256(b"wrong").hexdigest() if tamper_digest else digest,
    }
    _receipt_path(run_dir, ref).write_text(
        json.dumps({"receipt": receipt, "result": stored}, ensure_ascii=False),
        encoding="utf-8",
    )
    return receipt


def _state(run_dir: Path) -> SourceState:
    return SourceState(trees=RunTrees(run_id=uuid.uuid4(), run_dir=run_dir))


def _selection(ref: str, **overrides: Any) -> dict[str, Any]:
    raw = {
        "source_kind": "market_receipt",
        "ref": ref,
        "supports": "行情快照支持估值判断",
        "material_type": "tool_receipt_fragment",
    }
    raw.update(overrides)
    return normalize_selection(raw)


def _code(excinfo: pytest.ExceptionInfo[CollaborationError]) -> str:
    return str(excinfo.value)


def test_market_quote_receipt_packs_the_host_bytes(tmp_path: Path) -> None:
    ref = _ref()
    receipt = _write_receipt(tmp_path, ref)
    selection = _selection(ref)

    material = read_source(selection, _state(tmp_path))
    expected = json.dumps(
        {
            "ok": True,
            "symbols": ["000001.SZ"],
            "last_price": 41.79,
            "retrieved_at": receipt["as_of"],
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")

    assert material.ref == ref
    assert material.attests == ("tool_receipt",)
    assert material.data == expected
    assert material.source_sha256 == hashlib.sha256(expected).hexdigest()
    assert material.source_time == "2026-11-27"

    item = build_item(index=0, selection=selection, material=material)
    assert item.meta["material_type"] == "tool_receipt_fragment"
    assert item.meta["attests"] == ["tool_receipt"]
    assert item.meta["source_label"] == "market:market_quote"
    assert item.meta["source_time"] == "2026-11-27"
    assert item.meta["source_time_unknown"] is False
    assert item.meta["verification_status"] is None
    assert item.data == expected


def test_watch_receipt_without_as_of_stays_unknown(tmp_path: Path) -> None:
    ref = _ref("wref")
    _write_receipt(
        tmp_path,
        ref,
        tool="get_watch_targets",
        result={"ok": True, "auto_manage": False, "targets": []},
        as_of=None,
    )
    # A model-supplied date must not fill the gap.
    selection = _selection(ref, source_time="2026-10-27")

    material = read_source(selection, _state(tmp_path))
    assert material.source_time == "unknown"

    item = build_item(index=0, selection=selection, material=material)
    assert item.meta["source_time"] == "unknown"
    assert item.meta["source_time_unknown"] is True


@pytest.mark.parametrize(
    "as_of,expected",
    [
        ("2026-11-27T10:00:00+08:00", "2026-11-27"),
        ("2026-11-27", "2026-11-27"),
        ("2026-10-27junk", "unknown"),
        ("2026-1-2T10:00:00", "unknown"),
        ("10:00:00", "unknown"),
        (None, "unknown"),
    ],
)
def test_as_of_is_parsed_as_a_timestamp_not_truncated(
    tmp_path: Path, as_of: str | None, expected: str
) -> None:
    ref = _ref()
    _write_receipt(tmp_path, ref, as_of=as_of)
    material = read_source(_selection(ref), _state(tmp_path))
    assert material.source_time == expected


def test_prefix_and_tool_must_match(tmp_path: Path) -> None:
    mref = _ref("mref")
    _write_receipt(tmp_path, mref, tool="get_watch_targets")
    wref = _ref("wref")
    _write_receipt(tmp_path, wref, tool="market_quote")

    with pytest.raises(CollaborationError) as mref_error:
        read_source(_selection(mref), _state(tmp_path))
    assert _code(mref_error) == "source_not_found"

    with pytest.raises(CollaborationError) as wref_error:
        read_source(_selection(wref), _state(tmp_path))
    assert _code(wref_error) == "source_not_found"


def test_tampered_result_is_rejected(tmp_path: Path) -> None:
    ref = _ref()
    _write_receipt(tmp_path, ref, tamper_result=True)
    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_digest_mismatch"


def test_wrong_digest_is_rejected(tmp_path: Path) -> None:
    ref = _ref()
    _write_receipt(tmp_path, ref, tamper_digest=True)
    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_digest_mismatch"


def test_non_utf8_receipt_keeps_its_own_code(tmp_path: Path) -> None:
    ref = _ref()
    _write_receipt(tmp_path, ref)
    path = _receipt_path(tmp_path, ref)
    path.write_bytes(path.read_bytes() + b"\xff\xfe")

    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_not_utf8"


def test_malformed_json_receipt_is_not_found(tmp_path: Path) -> None:
    ref = _ref()
    _write_receipt(tmp_path, ref)
    _receipt_path(tmp_path, ref).write_bytes(b'{"receipt": ')

    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_not_found"


@pytest.mark.parametrize("tool", [[], {"name": "market_quote"}, None, 7])
def test_non_string_tool_is_a_stable_code(tmp_path: Path, tool: Any) -> None:
    ref = _ref()
    _write_receipt(tmp_path, ref, tool=tool)
    # A JSON list is unhashable: the allowlist lookup must not raise TypeError.
    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_not_found"


def test_missing_or_foreign_ref_is_not_found(tmp_path: Path) -> None:
    foreign = tmp_path / "other-run"
    ref = _ref()
    _write_receipt(foreign, ref)

    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_not_found"


@pytest.mark.parametrize(
    "ref",
    [
        "mref:../../etc/passwd",
        "mref:0123456789abcdef0123456789abcde",
        "mref:" + "0" * 31,
        "mref:" + "0" * 33,
        "/run/market/" + "0" * 32 + ".json",
        "MREF:" + "0" * 32,
    ],
)
def test_path_shaped_or_malformed_ref_is_not_found(tmp_path: Path, ref: str) -> None:
    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_not_found"


def test_symlinked_receipt_is_not_followed(tmp_path: Path) -> None:
    ref = _ref()
    outside = tmp_path / "outside.json"
    _write_receipt(tmp_path, ref)
    receipt_path = tmp_path / "run" / "market" / f"{ref.split(':', 1)[1]}.json"
    outside.write_text(receipt_path.read_text(encoding="utf-8"), encoding="utf-8")
    receipt_path.unlink()
    os.symlink(outside, receipt_path)

    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref), _state(tmp_path))
    assert _code(excinfo) == "source_not_found"


def test_large_full_receipt_requires_quote(tmp_path: Path) -> None:
    ref = _ref()
    result = {
        "ok": True,
        "last_price": 41.79,
        "items": [{"as_of": "2026-11-26", "close": 41.0, "note": "x" * 200} for _ in range(60)],
    }
    _write_receipt(tmp_path, ref, tool="market_history", result=result, as_of=None)

    with pytest.raises(CollaborationError) as excinfo:
        read_source(_selection(ref, mode="full"), _state(tmp_path))
    assert _code(excinfo) == "source_too_large"
    assert excinfo.value.detail["reason"] == "receipt_requires_quote"

    quoted = _selection(ref, mode="quote", quote='"last_price": 41.79')
    material = read_source(quoted, _state(tmp_path))
    item = build_item(index=0, selection=quoted, material=material)
    assert b'"last_price": 41.79' in item.data


def test_receipt_ref_under_corpus_receipt_names_the_right_kind(tmp_path: Path) -> None:
    ref = _ref()
    _write_receipt(tmp_path, ref)
    selection = normalize_selection(
        {
            "source_kind": "corpus_receipt",
            "ref": ref,
            "supports": "行情快照支持估值判断",
            "material_type": "tool_receipt_fragment",
        }
    )
    with pytest.raises(CollaborationError) as excinfo:
        read_source(selection, _state(tmp_path))
    assert _code(excinfo) == "source_not_supported"
    assert excinfo.value.detail["reason"] == "market_receipt_requires_own_kind"


@pytest.mark.parametrize("ref", ["https://example.com/a", "web:abc", "web_ref:abc"])
def test_web_ref_is_explicitly_unsupported(tmp_path: Path, ref: str) -> None:
    selection = normalize_selection(
        {
            "source_kind": "corpus_receipt",
            "ref": ref,
            "supports": "网页原文支持判断",
            "material_type": "tool_receipt_fragment",
        }
    )
    with pytest.raises(CollaborationError) as excinfo:
        read_source(selection, _state(tmp_path))
    assert _code(excinfo) == "source_not_supported"
    assert excinfo.value.detail["reason"] == "web_receipt_unavailable"


def test_market_receipt_rejects_other_material_types() -> None:
    with pytest.raises(CollaborationError) as excinfo:
        normalize_selection(
            {
                "source_kind": "market_receipt",
                "ref": "mref:" + "0" * 32,
                "supports": "行情快照支持估值判断",
                "material_type": "original",
            }
        )
    assert _code(excinfo) == "material_type_conflict"


def test_market_receipt_defaults_to_its_only_legal_material_type() -> None:
    selection = normalize_selection(
        {
            "source_kind": "market_receipt",
            "ref": "mref:" + "0" * 32,
            "supports": "行情快照支持估值判断",
        }
    )
    assert selection["material_type"] == "tool_receipt_fragment"
