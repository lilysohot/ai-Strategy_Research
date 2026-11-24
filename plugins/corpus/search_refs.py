"""Persistent, content-addressed search receipts; never evidence delivery by themselves.

One receipt retains the original v1 hit, including its complete scope and hashes.
Short references are aliases, not authority: fetch still checks the live source,
and the ledger counts only intact text actually present in a tool message.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

CONTRACT = "native-search-evidence-v2"
_SCOPE = re.compile(r"sref:([0-9a-f]{64})\Z")
_EVIDENCE = re.compile(r"eref:([0-9a-f]{64}):(0|[1-9][0-9]{0,3})\Z")
_MAX_BYTES = 256_000


class SearchReferenceError(ValueError):
    """An unavailable, damaged, or mismatched receipt; callers must not guess."""


def _root() -> Path:
    configured = os.environ.get("CORPUS_SEARCH_REF_ROOT", "").strip()
    return (
        Path(configured).expanduser().resolve()
        if configured
        else (Path(__file__).resolve().parents[2] / "data/corpus-search-refs")
    )


def _store(hit: dict[str, Any]) -> str:
    record = {"version": 1, "target": os.environ.get("CORPUS_TARGET_DB", ""), "hit": hit}
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > _MAX_BYTES:
        raise SearchReferenceError("search_receipt_too_large")
    digest = hashlib.sha256(raw).hexdigest()
    root = _root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".receipt-", dir=root)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, root / (digest + ".json"))
    finally:
        Path(name).unlink(missing_ok=True)
    return digest


def _hit_from_raw(
    digest: str,
    raw: bytes,
    doc_id: str | None,
    expected_target: str | None,
) -> dict[str, Any]:
    if len(raw) > _MAX_BYTES or hashlib.sha256(raw).hexdigest() != digest:
        raise SearchReferenceError("search_receipt_integrity_error")
    target = (
        expected_target
        if expected_target is not None
        else os.environ.get("CORPUS_TARGET_DB", "")
    )
    try:
        record = json.loads(raw)
        hit = record["hit"]
        if (
            record["version"] != 1
            or record["target"] != target
            or (doc_id is not None and hit["doc_id"] != doc_id)
            or hit["doc_id"] != "cv2:" + hit["build_id"]
            or hit.get("evidence_contract") not in (None, "native-search-evidence-v1")
        ):
            raise SearchReferenceError("search_receipt_binding_mismatch")
        return hit
    except (ValueError, KeyError, TypeError) as exc:
        raise SearchReferenceError("search_receipt_unavailable_or_invalid") from exc


def _load(
    digest: str,
    doc_id: str | None,
    *,
    root: Path | None = None,
    expected_target: str | None = None,
) -> dict[str, Any]:
    base = Path(root) if root is not None else _root()
    try:
        with (base / (digest + ".json")).open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
    except OSError as exc:
        raise SearchReferenceError("search_receipt_unavailable_or_invalid") from exc
    return _hit_from_raw(digest, raw, doc_id, expected_target)


def parse_evidence_selection(
    ref: str,
    raw: bytes,
    *,
    expected_target: str | None = None,
) -> dict[str, Any]:
    """Bind one already-read receipt to its document, block and exact text."""
    match = _EVIDENCE.fullmatch(ref) if isinstance(ref, str) else None
    if not match:
        raise SearchReferenceError("invalid_search_evidence_reference")
    hit = _hit_from_raw(match[1], raw, None, expected_target)
    return _selection_from_hit(hit, ref)


def _selection_from_hit(hit: dict[str, Any], ref: str) -> dict[str, Any]:
    from plugins.corpus.search_evidence import search_evidence_items

    match = _EVIDENCE.fullmatch(ref)
    items = search_evidence_items(hit)
    index = int(match[2]) if match else -1
    if index < 0 or index >= len(items):
        raise SearchReferenceError("search_evidence_member_missing")
    item = items[index]
    return {
        "doc_id": hit["doc_id"],
        "locator": item["locator"],
        "quote": item["text"],
        "source_start": item["fragment"]["start"],
        "source_end": item["fragment"]["end"],
    }


def resolve_scope(doc_id: str, ref: str) -> dict[str, Any]:
    """Restore one immutable offered scope; does not register its text as read."""
    match = _SCOPE.fullmatch(ref) if isinstance(ref, str) else None
    if not match:
        raise SearchReferenceError("invalid_search_scope_reference")
    return _load(match[1], doc_id)


def resolve_scope_by_ref(ref: str) -> dict[str, Any]:
    """Restore a candidate hit from its handle alone, with the same binding checks.

    Navigation-mode fetch passes only ``sref:<digest>``; the document version and
    ordered candidate locators must come from the validated receipt, never from
    a model-authored ``doc_id`` or a fresh search over the title.
    """
    match = _SCOPE.fullmatch(ref) if isinstance(ref, str) else None
    if not match:
        raise SearchReferenceError("invalid_search_scope_reference")
    hit = _load(match[1], None)
    doc_id = hit.get("doc_id")
    if not isinstance(doc_id, str) or not doc_id.startswith("cv2:"):
        raise SearchReferenceError("search_receipt_binding_mismatch")
    locators = hit.get("context_locators")
    if not isinstance(locators, list) or not locators:
        raise SearchReferenceError("search_receipt_candidate_scope_missing")
    return hit


def resolve_evidence(
    doc_id: str,
    ref: str,
    *,
    root: Path | None = None,
    expected_target: str | None = None,
) -> dict[str, Any]:
    """Restore an excerpt's canonical locator and full verification metadata."""
    from plugins.corpus.search_evidence import search_evidence_items

    match = _EVIDENCE.fullmatch(ref) if isinstance(ref, str) else None
    if not match:
        raise SearchReferenceError("invalid_search_evidence_reference")
    items = search_evidence_items(
        _load(match[1], doc_id, root=root, expected_target=expected_target)
    )
    index = int(match[2])
    if index >= len(items):
        raise SearchReferenceError("search_evidence_member_missing")
    return items[index]


def canonical_locator(doc_id: str, locator: str) -> str:
    """Leave historical chunk handles intact, resolve only explicit evidence aliases."""
    if locator.startswith("eref:"):
        return str(resolve_evidence(doc_id, locator)["locator"])
    return locator


def resolve_evidence_selection(
    ref: str,
    *,
    root: Path | None = None,
    expected_target: str | None = None,
) -> dict[str, Any]:
    """Bind an ID-only selection to its original document, block and exact text."""
    match = _EVIDENCE.fullmatch(ref) if isinstance(ref, str) else None
    if not match:
        raise SearchReferenceError("invalid_search_evidence_reference")
    hit = _load(match[1], None, root=root, expected_target=expected_target)
    return _selection_from_hit(hit, ref)


def offered_hit(hit: dict[str, Any]) -> dict[str, Any]:
    """Decode scope metadata for the ledger, never promote stored excerpts to delivered."""
    if hit.get("evidence_contract") != CONTRACT:
        return hit
    try:
        return resolve_scope(hit.get("doc_id", ""), hit.get("scope_ref", ""))
    except SearchReferenceError:
        return {}


def evidence_items(hit: dict[str, Any]) -> list[dict[str, Any]]:
    """Verify each visible text against its own persisted receipt and scope binding."""
    from plugins.corpus.search_evidence import search_evidence_items

    original = offered_hit(hit)
    if not original:
        return []
    expected = search_evidence_items(original)
    prefix = "eref:" + hit["scope_ref"][5:] + ":"
    excerpts = hit.get("excerpts")
    if not isinstance(excerpts, list):
        return []
    result = []
    for excerpt in excerpts:
        if not isinstance(excerpt, dict):
            continue
        ref = excerpt.get("ref")
        match = _EVIDENCE.fullmatch(ref) if isinstance(ref, str) else None
        if not isinstance(ref, str) or not match or not ref.startswith(prefix):
            continue
        index = int(match[2])
        if index < len(expected) and excerpt.get("text") == expected[index]["text"]:
            result.append(expected[index])
    return result


def compact_hit(hit: dict[str, Any]) -> dict[str, Any]:
    """Move verified metadata to disk while preserving all selected raw text."""
    from plugins.corpus.search_evidence import search_evidence_items

    items = search_evidence_items(hit)
    spans = hit.get("evidence_spans", [])
    if len(items) != len(spans):
        raise SearchReferenceError("invalid_producer_evidence")
    digest = _store(hit)
    # Remove only exact verified substrings and their immediately preceding renderer
    # labels. Any unmarked/partial text stays an explicitly non-citable preview.
    snippet = hit["snippet"]
    pieces = []
    pos = 0
    label = re.compile(r"【\d+/\d+(?:｜p[^】]*)?】〔原文字符\d+:\d+[^〕]*〕$")
    for span in spans:
        left, right = span["snippet_start"], span["snippet_end"]
        pieces.append(label.sub("", snippet[pos:left]))
        pos = right
    pieces.append(snippet[pos:])
    preview = "".join(pieces).strip()
    # The available block count replaces the renderer's final hidden-block notice.
    preview = re.sub(r"(?:^|\n)（同源另有\d+块未展示，可按句柄补读）$", "", preview).strip()
    return {
        "doc_id": hit["doc_id"],
        "title": hit["title"],
        "published": hit["published"],
        "ingested_at": hit.get("ingested_at"),
        "publication_date_basis": hit.get("publication_date_basis", "unknown"),
        "excerpts": [
            {"text": item["text"], "ref": f"eref:{digest}:{i}"} for i, item in enumerate(items)
        ],
        **({"preview": preview} if preview else {}),
        "evidence_contract": CONTRACT,
        "scope_ref": "sref:" + digest,
        "available_blocks": len(hit["context_locators"]),
        "table_chunks": hit.get("table_chunks", 0),
        "table_chunks_scope": "retrieved_chunks_classified_as_table",
        "source_table_count": None,
    }
