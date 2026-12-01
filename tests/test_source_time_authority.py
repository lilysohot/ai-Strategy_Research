"""F04: the host receipt, never the model or a filename, decides ``source_time``.

Field Run 4a2e4c84 packaged an undated docx as ``source_time=2026-10-27`` with
``source_time_unknown=false`` while ``corpus_search`` reported no publication
date and the final text said the date was unknown. The rules asserted here:

* a receipt owns its point in time (market ``as_of``, corpus recorded date);
* a declared date on a receipt selection is dropped, not used as a fallback;
* a corpus date counts only when the corpus recorded a reviewed/admission basis —
  a filename guess is not a publication date;
* other source kinds keep honouring the declared date.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from plugins.corpus.tool_refs import fetch_evidence_ref, publish_fetch_references
from server.super_link.evidence import (
    SourceMaterial,
    build_item,
    canonical_request,
    normalize_selection,
    request_digest,
)
from server.super_link.sources import RunTrees, SourceState, read_source

QUOTE = "2026 年 10 月，公司单季度营业收入同比增长 12.3%。"


@pytest.fixture
def corpus_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A run tree whose corpus receipt directory is the writer's own root."""
    root = tmp_path / "run" / "corpus" / "tool-refs"
    root.mkdir(parents=True)
    monkeypatch.setenv("CORPUS_TOOL_REF_ROOT", str(root))
    monkeypatch.delenv("CORPUS_TARGET_DB", raising=False)
    return tmp_path


def _state(run_dir: Path) -> SourceState:
    return SourceState(trees=RunTrees(run_id=uuid4(), run_dir=run_dir), corpus_target="")


def _store_written_receipt(run_dir: Path, item: dict[str, Any]) -> str:
    """Write through the production writer so the ref is the real one."""
    item = dict(item)
    item.setdefault("evidence_ref", fetch_evidence_ref("doc-1", item))
    body = json.dumps({"doc_id": "doc-1", "items": [item]}, ensure_ascii=False)
    payload = json.loads(publish_fetch_references(body))
    return str(payload["items"][0]["evidence_ref"])


def _store_recorded_date_receipt(
    run_dir: Path,
    *,
    published: str | None,
    basis: str | None,
) -> str:
    """Mirror the receipt format with a corpus-recorded date.

    No writer emits ``published`` yet, so a dated receipt is built here; the
    reader must still accept it and must refuse a non-publication basis.
    """
    value: dict[str, Any] = {
        "doc_id": "doc-1",
        "locator": "p1:u1",
        "quote": QUOTE,
        "source_start": 0,
        "source_end": len(QUOTE),
    }
    if published is not None or basis is not None:
        value["published"] = published
        value["published_basis"] = basis
    record = {"version": 1, "target": "", "kind": "ce", "value": value}
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ref = "ce:" + hashlib.sha256(raw).hexdigest()[:32]
    (run_dir / "run" / "corpus" / "tool-refs" / f"{ref.split(':', 1)[1]}.json").write_bytes(raw)
    return ref


def _receipt_selection(ref: str, **overrides: Any) -> dict[str, Any]:
    raw = {
        "source_kind": "corpus_receipt",
        "ref": ref,
        "supports": "单季度营收同比增长支持景气判断",
        "material_type": "tool_receipt_fragment",
    }
    raw.update(overrides)
    return normalize_selection(raw)


def test_an_undated_receipt_keeps_the_request_date_but_packs_unknown(
    corpus_run: Path,
) -> None:
    ref = _store_written_receipt(corpus_run, {"locator": "p1:u1", "text": QUOTE})
    # The field's own value: a filename-style date the model supplied.
    selection = _receipt_selection(ref, source_time="2026-10-27")
    # It stays part of the request so the digest can tell the three forms apart
    # (contracts §7.9), but it never reaches the package metadata.
    assert selection["source_time"] == "2026-10-27"

    material = read_source(selection, _state(corpus_run))
    assert material.source_time == "unknown"

    item = build_item(index=0, selection=selection, material=material)
    assert item.meta["source_time"] == "unknown"
    assert item.meta["source_time_unknown"] is True
    assert item.data == QUOTE.encode("utf-8")


@pytest.mark.parametrize("basis", ["reviewed_metadata", "admission"])
def test_a_recorded_publication_date_is_used(corpus_run: Path, basis: str) -> None:
    ref = _store_recorded_date_receipt(corpus_run, published="2026-10-27", basis=basis)
    selection = _receipt_selection(ref)

    material = read_source(selection, _state(corpus_run))
    assert material.source_time == "2026-10-27"

    item = build_item(index=0, selection=selection, material=material)
    assert item.meta["source_time"] == "2026-10-27"
    assert item.meta["source_time_unknown"] is False


@pytest.mark.parametrize(
    "published,basis",
    [
        ("2026-10-27", "unambiguous_filename_date"),
        ("2026-10-27", None),
        ("2026-10-27", "guess"),
        (None, "reviewed_metadata"),
        ("10月27日", "reviewed_metadata"),
    ],
)
def test_a_non_publication_basis_is_not_a_date(
    corpus_run: Path, published: str | None, basis: str | None
) -> None:
    ref = _store_recorded_date_receipt(corpus_run, published=published, basis=basis)
    material = read_source(_receipt_selection(ref), _state(corpus_run))
    assert material.source_time == "unknown"


@pytest.mark.parametrize(
    "published",
    [
        "2026-10-27junk",
        "2026-1-2",
        "2026-02-30",
        "20261027",
        "2026-10-27T00:00:00",
    ],
)
def test_a_malformed_publication_date_stays_unknown(corpus_run: Path, published: str) -> None:
    """Only a complete ``YYYY-MM-DD`` is a known date; no truncation, no leniency."""
    ref = _store_recorded_date_receipt(corpus_run, published=published, basis="reviewed_metadata")
    material = read_source(_receipt_selection(ref), _state(corpus_run))
    assert material.source_time == "unknown"


@pytest.mark.parametrize("source_kind", ["corpus_receipt", "market_receipt"])
def test_receipt_requests_keep_the_declared_date_for_the_digest(source_kind: str) -> None:
    """Omitted / ``unknown`` / a date are different request intents (contracts §7.9)."""
    ref = ("ce:" if source_kind == "corpus_receipt" else "mref:") + "0" * 32

    def digest(**extra: Any) -> str:
        selection: dict[str, Any] = {
            "source_kind": source_kind,
            "ref": ref,
            "supports": "回执支持正文判断",
            "material_type": "tool_receipt_fragment",
        }
        selection.update(extra)
        return request_digest(
            canonical_request(declaration="materials_support", note="", selections=[selection])
        )

    omitted = digest()
    unknown = digest(source_time="unknown")
    dated = digest(source_time="2026-10-27")
    assert len({omitted, unknown, dated}) == 3


def test_a_declared_date_on_a_market_receipt_is_not_metadata() -> None:
    selection = normalize_selection(
        {
            "source_kind": "market_receipt",
            "ref": "mref:" + "0" * 32,
            "supports": "快照支持估值判断",
            "material_type": "tool_receipt_fragment",
            "source_time": "2026-10-27",
        }
    )
    assert selection["source_time"] == "2026-10-27"

    data = b'{"ok": true}'
    material = SourceMaterial(
        ref="mref:" + "0" * 32,
        label="market:get_watch_targets",
        data=data,
        attests=("tool_receipt",),
        source_sha256=hashlib.sha256(data).hexdigest(),
    )
    item = build_item(index=0, selection=selection, material=material)
    assert item.meta["source_time"] == "unknown"
    assert item.meta["source_time_unknown"] is True


def test_other_sources_still_honour_a_declared_date() -> None:
    """The receipt rule must not become "the model may never state a date"."""
    selection = normalize_selection(
        {
            "source_kind": "handoff",
            "ref": "",
            "message_id": None,
            "supports": "上游结论支持范围判断",
            "material_type": "research_synthesis",
            "mode": "full",
            "source_time": "2026-09-30",
        }
    )
    assert selection["source_time"] == "2026-09-30"

    data = b"upstream report body"
    material = SourceMaterial(
        ref="",
        label="handoff:report",
        data=data,
        attests=("host_digest",),
        source_sha256=hashlib.sha256(data).hexdigest(),
    )
    item = build_item(index=0, selection=selection, material=material)
    assert item.meta["source_time"] == "2026-09-30"
    assert item.meta["source_time_unknown"] is False
