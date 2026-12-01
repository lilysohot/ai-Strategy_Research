"""Host-prepared, bounded evidence packages (delivery contract v3).

Pure decisions only: no database, no model calls, no implicit search. The runtime
keeps authorization, transactions and storage; this module answers three
questions - what a selection means, how many bytes of it may travel, and how the
package is fingerprinted.

Two offset families are kept apart on purpose:

* ``locator.start/end`` - the quoted span the model pointed at;
* ``locator.context_start/end`` - the bounded window actually stored in the item.

The stored window is what gets digested, counted and shown to the inspector, so a
quote such as "revenue grew" keeps the surrounding "did not" that reverses it.
Offsets are UTF-8 byte offsets; matching runs on characters, so a match can never
land inside a code point.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from server.super_link.contracts import CollaborationError

EVIDENCE_CONTRACT_VERSION = 3

MAX_ITEMS = 4
MAX_ITEM_BYTES = 64_000
MAX_PACKAGE_BYTES = 128_000
MAX_PACKAGE_CHARS = 64_000
MAX_NOTE_CHARS = 500
MAX_TITLE_CHARS = 80
MAX_SUPPORTS_CHARS = 300
MAX_REF_CHARS = 500
EXCERPT_CONTEXT_DEFAULT = 200
EXCERPT_CONTEXT_MAX = 400

SOURCE_KINDS = frozenset(
    {"handoff", "output", "inbox", "recovery", "inherited", "corpus_receipt", "market_receipt"}
)
MATERIAL_TYPES = frozenset({"original", "excerpt", "tool_receipt_fragment", "research_synthesis"})
MODES = frozenset({"full", "quote"})
DECLARATIONS = frozenset({"materials_support", "independent_verification", "no_material_facts"})
ATTESTATIONS = frozenset({"host_digest", "worker_provenance", "host_state", "tool_receipt"})
VERIFICATION_STATUSES = frozenset(
    {
        "not_assessed",
        "partial",
        "passed_for_declared_checks",
        "failed_for_declared_checks",
        "scope_unavailable",
    }
)
_SCOPED_STATUSES = frozenset(
    {"partial", "passed_for_declared_checks", "failed_for_declared_checks"}
)


def sha256_bytes(data: bytes) -> str:
    """Content digest used for every package, item and retry comparison."""
    return hashlib.sha256(data).hexdigest()


def _fail(code: str) -> CollaborationError:
    """Stable business error; callers map it straight to the channel payload."""
    return CollaborationError(code)


def _optional_str(value: Any, *, limit: int, code: str = "invalid_selection") -> str | None:
    """Type check first, then length: unhashable/odd types must not leak TypeError."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise _fail(code)
    if len(value) > limit:
        raise _fail(code)
    return value


def _collapse(value: str) -> str:
    return " ".join(value.split())


def _enum(value: Any, allowed: frozenset[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise _fail("invalid_selection")
    return value


def normalize_selection(raw: dict[str, Any]) -> dict[str, Any]:
    """Freeze one selection into the canonical shape used for hashing.

    Only request intent is kept. ``occurrence`` deliberately stays ``None`` when
    the caller omitted it: collapsing that to ``0`` would let a same-key retry
    replay a package whose quote was ambiguous under the omitted form.
    """
    if not isinstance(raw, dict):
        raise _fail("invalid_selection")
    source_kind = _enum(raw.get("source_kind"), SOURCE_KINDS)

    # ``ref`` is compared verbatim: a trailing space is a different request, and
    # normalising here would let two distinct paths share one digest.
    ref = _optional_str(raw.get("ref"), limit=MAX_REF_CHARS)

    message_id: str | None = None
    if raw.get("message_id") is not None:
        candidate = raw["message_id"]
        if not isinstance(candidate, str):
            raise _fail("invalid_selection")
        try:
            message_id = str(uuid.UUID(candidate))
        except ValueError as exc:
            raise _fail("invalid_selection") from exc
    if source_kind == "inbox" and message_id is None:
        raise _fail("invalid_selection")

    mode = raw.get("mode")
    mode = "full" if mode is None else _enum(mode, MODES)

    quote = raw.get("quote")
    if mode == "quote":
        if not isinstance(quote, str) or not quote:
            raise _fail("invalid_selection")
    else:
        quote = None

    occurrence = raw.get("occurrence")
    if occurrence is not None:
        if not isinstance(occurrence, int) or isinstance(occurrence, bool):
            raise _fail("invalid_selection")
        if occurrence < 0:
            raise _fail("invalid_selection")

    context_chars = raw.get("context_chars")
    if context_chars is None:
        context_chars = EXCERPT_CONTEXT_DEFAULT
    if not isinstance(context_chars, int) or isinstance(context_chars, bool):
        raise _fail("invalid_selection")
    if not 0 <= context_chars <= EXCERPT_CONTEXT_MAX:
        raise _fail("invalid_selection")

    material_type = raw.get("material_type")
    if material_type is None:
        # A published member report is a synthesis unless the caller said
        # otherwise; a receipt has exactly one legal type, so default to it
        # rather than defaulting to ``original`` and failing a conflict check.
        if source_kind == "handoff":
            material_type = "research_synthesis"
        elif source_kind in {"corpus_receipt", "market_receipt"}:
            material_type = "tool_receipt_fragment"
        else:
            material_type = "original"
    material_type = _enum(material_type, MATERIAL_TYPES)
    if source_kind in {"corpus_receipt", "market_receipt"} and (
        material_type != "tool_receipt_fragment"
    ):
        raise _fail("material_type_conflict")
    if source_kind == "output" and material_type == "tool_receipt_fragment":
        raise _fail("material_type_conflict")

    title = _optional_str(raw.get("title"), limit=MAX_TITLE_CHARS)
    title = title.strip() if title else None
    if title == "":
        title = None

    supports = raw.get("supports")
    if not isinstance(supports, str) or len(supports) > MAX_SUPPORTS_CHARS:
        raise _fail("invalid_selection")
    supports = _collapse(supports)
    if not supports:
        raise _fail("invalid_selection")

    source_time = raw.get("source_time")
    if source_time is not None:
        if not isinstance(source_time, str):
            raise _fail("invalid_selection")
        if source_time != "unknown":
            try:
                datetime.strptime(source_time, "%Y-%m-%d")
            except ValueError as exc:
                raise _fail("invalid_selection") from exc
    # The declared value stays in the request so the digest distinguishes
    # omitted / explicit ``unknown`` / a concrete date (contracts §7.9). It is
    # not receipt metadata: ``build_item`` takes the host-recorded date there,
    # keeping "is this the same request?" separate from "who owns the date?".

    return {
        "source_kind": source_kind,
        "ref": ref,
        "message_id": message_id,
        "mode": mode,
        "quote": quote,
        "occurrence": occurrence,
        "context_chars": context_chars,
        "material_type": material_type,
        "title": title,
        "supports": supports,
        "source_time": source_time,
    }


def canonical_request(
    *,
    declaration: str,
    note: str,
    selections: list[dict[str, Any]],
) -> dict[str, Any]:
    """Request intent only; generated fields (digests, times, labels) never enter."""
    if not isinstance(declaration, str) or declaration not in DECLARATIONS:
        raise _fail("evidence_declaration_invalid")
    if not isinstance(note, str) or len(note) > MAX_NOTE_CHARS:
        raise _fail("invalid_selection")
    if not isinstance(selections, (list, tuple)) or not selections:
        raise _fail("invalid_selection")
    if len(selections) > MAX_ITEMS:
        raise _fail("evidence_items_exceeded")
    return {
        "declaration": declaration,
        "note": note.strip(),
        "selections": [normalize_selection(raw) for raw in selections],
    }


def request_digest(canonical: dict[str, Any]) -> str:
    """Stable digest of one prepare request; the only key a retry may compare."""
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256_bytes(payload.encode("utf-8"))


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeError as exc:
        raise _fail("source_not_utf8") from exc


def locate(text: str, selection: dict[str, Any]) -> tuple[int, int]:
    """Resolve a quote to character offsets, honouring "unspecified" occurrence."""
    quote = selection["quote"]
    if selection["mode"] == "full":
        return 0, len(text)
    if not isinstance(quote, str) or not quote:
        raise _fail("invalid_selection")
    matches: list[int] = []
    cursor = 0
    while True:
        # Overlapping matches still count: "aa" occurs twice in "aaa", and the
        # omitted-occurrence rule must see both before it may pick one.
        found = text.find(quote, cursor)
        if found < 0:
            break
        matches.append(found)
        cursor = found + 1
    if not matches:
        raise _fail("excerpt_not_found")
    occurrence = selection["occurrence"]
    if occurrence is None:
        if len(matches) > 1:
            # Omitted occurrence is not "the first one": ambiguity must stay visible.
            raise _fail("excerpt_ambiguous")
        return matches[0], matches[0] + len(quote)
    if occurrence >= len(matches):
        raise _fail("excerpt_not_found")
    start = matches[occurrence]
    return start, start + len(quote)


def context_bounds(text: str, start: int, end: int, context_chars: int) -> tuple[int, int]:
    """Character bounds of the window that will actually be stored and digested."""
    if context_chars <= 0:
        return start, end
    return max(0, start - context_chars), min(len(text), end + context_chars)


def _byte_offset(text: str, index: int) -> int:
    return len(text[:index].encode("utf-8"))


@dataclass(frozen=True)
class VerificationCheck:
    """One historical check, kept in the shape ``continuity_resources`` records.

    ``verification_scope`` used to be a list of strings; the real
    ``prior_resources.json`` carries structured records, and flattening them loses
    the criterion a "passed" verdict was measured against. Fields mirror
    ``_verification_for_ref`` (``continuity_resources.py:53-61``) exactly.
    """

    check_id: str
    criterion: str
    binding_id: str
    verdict: str
    job_id: str

    def as_dict(self) -> dict[str, str]:
        return {
            "check_id": self.check_id,
            "criterion": self.criterion,
            "binding_id": self.binding_id,
            "verdict": self.verdict,
            "job_id": self.job_id,
        }


@dataclass(frozen=True)
class SourceMaterial:
    """Bytes the host authorized for one selection, plus their provenance."""

    ref: str | None
    label: str
    data: bytes
    attests: tuple[str, ...]
    source_sha256: str
    source_run_id: str | None = None
    verification_status: str | None = None
    verification_scope: tuple[VerificationCheck, ...] | None = None
    # A corpus receipt already carries its own coordinates; the stored window is
    # the receipt's quote, so it must not be re-located by character search.
    locator_override: dict[str, Any] | None = None
    #: Host-derived point in time (``YYYY-MM-DD`` or ``unknown``). When set it
    #: overrides the selection's ``source_time``: a receipt's ``as_of`` is the
    #: only defensible time, and the model must not substitute a file mtime or a
    #: range endpoint for it.
    source_time: str | None = None


@dataclass(frozen=True)
class PackedItem:
    item_key: str
    file_name: str
    data: bytes
    meta: dict[str, Any]


@dataclass(frozen=True)
class PackedPackage:
    manifest: dict[str, Any]
    package_digest: str
    request_digest: str
    items: tuple[PackedItem, ...]


def _check_provenance(selection: dict[str, Any], material: SourceMaterial) -> None:
    unknown = set(material.attests) - ATTESTATIONS
    if unknown or not material.attests:
        raise _fail("source_provenance_invalid")
    status = material.verification_status
    if status is not None and status not in VERIFICATION_STATUSES:
        raise _fail("source_provenance_invalid")
    if status in _SCOPED_STATUSES and not material.verification_scope:
        # "Passed" without the checks it covered is a claim we cannot support.
        raise _fail("source_provenance_invalid")
    if selection["source_kind"] != "inherited" and status is not None:
        raise _fail("source_provenance_invalid")
    if selection["source_kind"] == "inherited" and status is None:
        raise _fail("source_provenance_invalid")
    for check in material.verification_scope or ():
        if not isinstance(check, VerificationCheck):
            raise _fail("source_provenance_invalid")


def _item_key(selection: dict[str, Any], item_sha: str) -> str:
    payload = json.dumps(
        {"selection": selection, "sha256": item_sha},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return sha256_bytes(payload.encode("utf-8"))[:32]


def build_item(
    *,
    index: int,
    selection: dict[str, Any],
    material: SourceMaterial,
) -> PackedItem:
    """Slice, verify and size one item; every failure is a stable error code."""
    _check_provenance(selection, material)
    if material.ref != selection["ref"]:
        # The reader must echo the exact ref it resolved; a mismatch would let a
        # label drift away from the bytes it describes.
        raise _fail("source_provenance_mismatch")
    digest = sha256_bytes(material.data)
    if material.source_sha256 != digest:
        raise _fail("source_digest_mismatch")
    if len(material.data) > MAX_ITEM_BYTES and selection["mode"] == "full":
        raise _fail("source_too_large")

    text = _decode(material.data)
    if material.locator_override is not None:
        # A tool receipt's excerpt is already exact: its coordinates are part of
        # the receipt, not something to re-derive from the quote text.
        stored = material.data
        if not stored:
            raise _fail("excerpt_not_found")
        if len(stored) > MAX_ITEM_BYTES:
            raise _fail("item_too_large")
        chars = len(text)
        locator = dict(material.locator_override)
    else:
        start, end = locate(text, selection)
        low, high = context_bounds(text, start, end, selection["context_chars"])
        stored = text[low:high].encode("utf-8")
        if not stored:
            raise _fail("excerpt_not_found")
        if len(stored) > MAX_ITEM_BYTES:
            raise _fail("item_too_large")
        chars = high - low
        locator = {
            "mode": selection["mode"],
            "start": _byte_offset(text, start),
            "end": _byte_offset(text, end),
            "occurrence": selection["occurrence"],
            "context_start": _byte_offset(text, low),
            "context_end": _byte_offset(text, high),
            "context_chars": selection["context_chars"],
        }

    item_sha = sha256_bytes(stored)
    key = _item_key(selection, item_sha)
    label = selection["title"] or material.label
    # A host-derived time wins: the receipt's ``as_of`` is the only defensible
    # point in time, and a model-supplied date must not silently replace it.
    # A receipt without a host date stays ``unknown`` instead of falling back
    # to the request value, which exists only for idempotency comparison.
    if selection["source_kind"] in {"corpus_receipt", "market_receipt"}:
        source_time = material.source_time or "unknown"
    else:
        source_time = (
            material.source_time if material.source_time is not None else selection["source_time"]
        )

    meta: dict[str, Any] = {
        "item_key": key,
        "file": f"{key}.txt",
        # Counts and digest describe the stored window, not the bare quote.
        "bytes": len(stored),
        "chars": chars,
        "sha256": item_sha,
        "source_kind": selection["source_kind"],
        "source_ref": selection["ref"],
        # An inbox item's ref is empty by design; only this id can find the delivery.
        "source_message_id": selection["message_id"],
        "source_label": label,
        "source_sha256": digest,
        "material_type": selection["material_type"],
        "attests": list(material.attests),
        "source_run_id": material.source_run_id,
        "verification_status": material.verification_status,
        "verification_scope": (
            [check.as_dict() for check in material.verification_scope]
            if material.verification_scope
            else None
        ),
        "locator": locator,
        "collected_at": None,
        "source_time": source_time,
        "source_time_unknown": source_time in {None, "unknown"},
        "supports": selection["supports"],
        "index": index,
    }
    return PackedItem(item_key=key, file_name=meta["file"], data=stored, meta=meta)


def _identity(selection: dict[str, Any]) -> tuple[Any, ...]:
    """One item's identity: same source *and* same span.

    Two excerpts from one file are different items; two inbox deliveries share an
    empty ``ref`` but differ by ``message_id``. Only an exact repeat is refused.
    """
    return (
        selection["source_kind"],
        selection["ref"],
        selection["message_id"],
        selection["mode"],
        selection["quote"],
        selection["occurrence"],
    )


def pack(
    *,
    package_key: str,
    declaration: str,
    note: str,
    selections: list[dict[str, Any]],
    reader: Callable[[dict[str, Any]], SourceMaterial],
    collected_at: datetime | None = None,
) -> PackedPackage:
    """Build every item and the manifest; nothing here touches storage."""
    if not isinstance(package_key, str):
        raise _fail("invalid_selection")
    try:
        package_uuid = str(uuid.UUID(package_key))
    except ValueError as exc:
        raise _fail("invalid_selection") from exc

    canonical = canonical_request(declaration=declaration, note=note, selections=selections)
    stamp = (collected_at or datetime.now(UTC)).astimezone(UTC)
    collected = stamp.isoformat().replace("+00:00", "Z")

    items: list[PackedItem] = []
    seen: set[tuple[Any, ...]] = set()
    total_bytes = 0
    total_chars = 0
    for index, selection in enumerate(canonical["selections"]):
        identity = _identity(selection)
        if identity in seen:
            raise _fail("invalid_selection")
        seen.add(identity)
        material = reader(selection)
        item = build_item(index=index, selection=selection, material=material)
        total_bytes += int(item.meta["bytes"])
        total_chars += int(item.meta["chars"])
        if total_bytes > MAX_PACKAGE_BYTES:
            raise _fail("evidence_budget_exceeded")
        if total_chars > MAX_PACKAGE_CHARS:
            raise _fail("evidence_chars_exceeded")
        item.meta["collected_at"] = collected
        items.append(item)

    if not items:
        raise _fail("invalid_selection")

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "package_key": package_uuid,
        "request_digest": request_digest(canonical),
        "declaration": canonical["declaration"],
        "note": canonical["note"],
        "created_at": collected,
        "items": [item.meta for item in items],
    }
    encoded = json.dumps(
        manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return PackedPackage(
        manifest=manifest,
        package_digest=sha256_bytes(encoded),
        request_digest=str(manifest["request_digest"]),
        items=tuple(items),
    )


__all__ = [
    "ATTESTATIONS",
    "DECLARATIONS",
    "EVIDENCE_CONTRACT_VERSION",
    "EXCERPT_CONTEXT_DEFAULT",
    "EXCERPT_CONTEXT_MAX",
    "MATERIAL_TYPES",
    "MAX_ITEMS",
    "MAX_ITEM_BYTES",
    "MAX_PACKAGE_BYTES",
    "MAX_PACKAGE_CHARS",
    "MODES",
    "SOURCE_KINDS",
    "VERIFICATION_STATUSES",
    "PackedItem",
    "PackedPackage",
    "SourceMaterial",
    "VerificationCheck",
    "build_item",
    "canonical_request",
    "context_bounds",
    "locate",
    "normalize_selection",
    "pack",
    "request_digest",
    "sha256_bytes",
]
