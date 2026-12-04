"""Bounded reads of the seven source kinds a delivery may cite.

Every reader answers one question - "what bytes did the host authorize for this
selection, and what can it attest about them?" - and returns a
:class:`~server.super_link.evidence.SourceMaterial`. Nothing here parses model
prose, searches for more files, or calls a model: the selection already names
one source and, for excerpts, the exact quote.

Authorization facts that need the database (frozen inbox set, recovery contract,
``prior_resources.json``) are gathered in the prepare entry point's read-only
phase and handed in as :class:`SourceState`; the file reads below then run with
no transaction open.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from server.super_link import safe_fs
from server.super_link.contracts import CollaborationError
from server.super_link.evidence import (
    SourceMaterial,
    VerificationCheck,
    sha256_bytes,
)

HANDOFF_PREFIX = "/outputs/scratch/handoffs/"
INHERITED_PREFIX = "/inputs/history/"
MAX_SCAN_BYTES = 4 * 1024 * 1024
#: ``mode=full`` on a market receipt is meant for a snapshot, not a whole price
#: series. Above this the caller must use ``mode=quote``; silent truncation would
#: make the digest describe something the reviewer never sees.
MAX_MARKET_RECEIPT_FULL_BYTES = 8_192

#: ``detail.reason`` values are frozen (contracts §6.1); callers may only branch
#: on these, so a reader never invents a new phrase.
REASON_WEB = "web_receipt_unavailable"
REASON_MARKET_KIND = "market_receipt_requires_own_kind"
REASON_RECEIPT_QUOTE = "receipt_requires_quote"
REASON_ARCHIVED = "archived_row_absent"
REASON_OWNED = "owned_delivery_authorization_undefined"
REASON_RECOVERY = "recovery_evidence_absent"
REASON_INHERITED = "not_in_inherited_manifest"


def _fail(code: str, reason: str | None = None, **detail: Any) -> CollaborationError:
    if reason is not None:
        detail = {"reason": reason, **detail}
    return CollaborationError(code, detail or None)


@dataclass
class ScanBudget:
    """Cumulative bytes one prepare request may scan across all its sources."""

    remaining: int = MAX_SCAN_BYTES

    def charge(self, amount: int) -> None:
        self.remaining -= amount
        if self.remaining < 0:
            raise _fail("source_too_large")


@dataclass(frozen=True)
class RunTrees:
    """Roots of one Run. Built by the host, never from a model-supplied path."""

    run_id: uuid.UUID
    run_dir: Path

    @property
    def outputs(self) -> Path:
        return self.run_dir / "ws" / "outputs"

    @property
    def inputs(self) -> Path:
        return self.run_dir / "inputs"

    @property
    def handoffs(self) -> Path:
        return self.outputs / "scratch" / "handoffs"


@dataclass(frozen=True)
class InboxFact:
    """One frozen inbox delivery the Run may cite (already reviewed)."""

    message_id: str
    source_run_id: str
    body: str
    evidence: dict[str, str]


class PrepareCancelled(Exception):
    """Internal: the phase-2 worker observed the timeout flag and gave up."""


@dataclass
class SourceState:
    """Everything one prepare may read, frozen before any file is touched.

    Database facts (inbox authorization, recovery origin, corpus roots) are
    resolved in phase 1; file contents — including the inherited manifest — are
    read lazily in phase 2 so a same-key conflict or a timeout can never cause
    an unbounded scan.
    """

    trees: RunTrees
    inbox: dict[str, InboxFact] = field(default_factory=dict)
    recovery_origin: str | None = None
    recovery_digests: frozenset[str] = frozenset()
    inherited_path: Path | None = None
    inherited: dict[str, dict[str, Any]] = field(default_factory=dict)
    inherited_unavailable: bool = False
    corpus_target: str = ""
    scan: ScanBudget = field(default_factory=ScanBudget)
    cancel: threading.Event | None = None

    def check_cancelled(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise PrepareCancelled()


def _parts(relative: Path) -> tuple[str, ...]:
    return tuple(part for part in relative.parts if part not in {"", "."})


def _read_run_bytes(
    trees: RunTrees,
    parts: tuple[str, ...],
    state: SourceState,
    *,
    reason: str | None = None,
) -> bytes:
    """Read one file under the Run through non-following descriptors."""
    state.check_cancelled()
    try:
        parent = safe_fs.open_chain(trees.run_dir, parts[:-1])
    except FileNotFoundError as exc:
        raise _fail("source_not_found", reason) from exc
    except OSError as exc:
        raise _fail("source_not_accessible") from exc
    try:
        data = safe_fs.read_child(parent, parts[-1], MAX_SCAN_BYTES)
    except FileNotFoundError as exc:
        raise _fail("source_not_found", reason) from exc
    except OSError as exc:
        # ELOOP from a symlinked component lands here: never follow it.
        raise _fail("source_not_accessible") from exc
    finally:
        os.close(parent)
    if len(data) > MAX_SCAN_BYTES:
        raise _fail("source_too_large")
    state.scan.charge(len(data))
    state.check_cancelled()
    return data


def _read_handoff(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    ref = selection["ref"] or ""
    if not ref.startswith(HANDOFF_PREFIX):
        raise _fail("source_not_found")
    relative = Path(ref.removeprefix("/outputs/"))
    pieces = _parts(relative)
    if len(pieces) < 4 or pieces[0] != "scratch" or pieces[1] != "handoffs":
        raise _fail("source_not_found")
    data = _read_run_bytes(state.trees, ("ws", "outputs", *pieces), state)
    manifest_parts = ("ws", "outputs", *pieces[:-1], f"{pieces[-1]}.handoff.json")
    try:
        raw_manifest = _read_run_bytes(state.trees, manifest_parts, state)
    except CollaborationError as exc:
        if str(exc) == "source_not_found":
            raise _fail("source_provenance_missing") from exc
        raise
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise _fail("source_provenance_missing") from exc
    if not isinstance(manifest, dict) or manifest.get("ref") != ref:
        # The ref is the identity: a manifest pointing elsewhere proves nothing.
        raise _fail("source_provenance_mismatch")
    if manifest.get("sha256") != sha256_bytes(data):
        raise _fail("source_digest_mismatch")
    producer = str(manifest.get("producer") or (pieces[2] if len(pieces) > 2 else ""))
    scope = "/".join(pieces[3:-1]) or producer
    return SourceMaterial(
        ref=ref,
        label=f"handoff:{producer}/{scope}".rstrip("/"),
        data=data,
        attests=("host_digest", "worker_provenance"),
        source_sha256=sha256_bytes(data),
    )


def _read_output(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    ref = selection["ref"] or ""
    if not ref or ref.startswith("/") or "\\" in ref:
        raise _fail("source_not_accessible")
    relative = Path(ref)
    pieces = _parts(relative)
    if any(part in {"", ".", ".."} for part in relative.parts) or not pieces:
        raise _fail("source_not_accessible")
    if pieces[0] == "scratch":
        # ``scratch`` is the internal namespace; a delivery may never publish it.
        raise _fail("source_not_accessible")
    data = _read_run_bytes(state.trees, ("ws", "outputs", *pieces), state)
    return SourceMaterial(
        ref=ref,
        label=f"output:{relative.as_posix()}",
        data=data,
        # Runtime bytes only: no artifacts row is consulted and no "archived"
        # claim may be implied.
        attests=("host_digest",),
        source_sha256=sha256_bytes(data),
    )


def _read_inbox(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    message_id = selection["message_id"] or ""
    fact = state.inbox.get(message_id)
    if fact is None:
        raise _fail("source_not_accessible")
    ref = selection["ref"]
    if ref:
        text = fact.evidence.get(ref)
        if text is None:
            raise _fail("source_not_found")
    else:
        text = fact.body
    data = text.encode("utf-8")
    return SourceMaterial(
        # Echo the selection verbatim: an empty ref stays empty, and the delivery
        # identity rides on ``source_message_id`` instead.
        ref=ref,
        label=f"inbox:{message_id[:8]}",
        data=data,
        attests=("host_state",),
        source_sha256=sha256_bytes(data),
        source_run_id=fact.source_run_id,
    )


def _recovery_key(ref: str) -> str:
    raw = str(ref or "")
    if raw.startswith("/inputs/"):
        raw = raw.removeprefix("/inputs/")
    return raw


def _read_recovery(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    key = _recovery_key(selection["ref"] or "")
    pieces = _parts(Path(key))
    if len(pieces) != 2 or pieces[0] != "recovery" or state.recovery_origin is None:
        raise _fail("source_not_found", REASON_RECOVERY)
    data = _read_run_bytes(state.trees, ("inputs", *pieces), state, reason=REASON_RECOVERY)
    digest = sha256_bytes(data)
    if digest not in state.recovery_digests:
        # The origin ledger has no archived copy with these bytes, so the staged
        # file is not a proven reuse of that Run's output.
        raise _fail("source_not_found", REASON_RECOVERY)
    return SourceMaterial(
        ref=selection["ref"],
        label=f"recovery:{pieces[1]}",
        data=data,
        attests=("host_state",),
        source_sha256=digest,
        source_run_id=state.recovery_origin,
    )


def _verification(resource: dict[str, Any]) -> tuple[str, tuple[VerificationCheck, ...] | None]:
    status = resource.get("verification_status")
    checks = resource.get("verification_checks")
    if not isinstance(status, str) or not isinstance(checks, list):
        # The manifest exists but the fields are unreadable: say so instead of
        # claiming a scope, and never downgrade to "passed".
        return "scope_unavailable", None
    records: list[VerificationCheck] = []
    for raw in checks:
        if not isinstance(raw, dict):
            return "scope_unavailable", None
        records.append(
            VerificationCheck(
                check_id=str(raw.get("check_id") or ""),
                criterion=str(raw.get("criterion") or ""),
                binding_id=str(raw.get("binding_id") or ""),
                verdict=str(raw.get("verdict") or ""),
                job_id=str(raw.get("job_id") or ""),
            )
        )
    return status, tuple(records) or None


def load_inherited(state: SourceState) -> dict[str, dict[str, Any]]:
    """Read the staged manifest on first use, inside the bounded phase-2 read."""
    if state.inherited or state.inherited_unavailable or state.inherited_path is None:
        return state.inherited
    state.check_cancelled()
    try:
        parent = safe_fs.open_root(state.trees.run_dir)
    except OSError:
        state.inherited_unavailable = True
        return state.inherited
    try:
        raw = safe_fs.read_child(parent, "prior_resources.json", MAX_SCAN_BYTES)
    except OSError:
        state.inherited_unavailable = True
        return state.inherited
    finally:
        os.close(parent)
    if len(raw) > MAX_SCAN_BYTES:
        raise _fail("source_too_large")
    state.scan.charge(len(raw))
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError):
        state.inherited_unavailable = True
        return state.inherited
    resources = manifest.get("resources") if isinstance(manifest, dict) else None
    for entry in resources or []:
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            state.inherited[entry["path"]] = entry
    if not state.inherited:
        state.inherited_unavailable = True
    return state.inherited


def _read_inherited(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    ref = selection["ref"] or ""
    if not ref.startswith(INHERITED_PREFIX):
        raise _fail("source_not_found", REASON_INHERITED)
    resource = load_inherited(state).get(ref)
    if resource is None:
        raise _fail("source_not_found", REASON_INHERITED)
    relative = ref.removeprefix("/inputs/")
    pieces = _parts(Path(relative))
    if len(pieces) < 2 or pieces[0] != "history":
        raise _fail("source_not_found", REASON_INHERITED)
    data = _read_run_bytes(state.trees, ("inputs", *pieces), state, reason=REASON_INHERITED)
    if sha256_bytes(data) != str(resource.get("sha256") or ""):
        raise _fail("source_digest_mismatch")
    status, scope = _verification(resource)
    return SourceMaterial(
        ref=ref,
        label=f"inherited:{resource.get('kind') or 'upload'}",
        data=data,
        attests=("host_state",),
        source_sha256=sha256_bytes(data),
        source_run_id=str(resource.get("source_run_id") or "") or None,
        verification_status=status,
        verification_scope=scope,
    )


_CORPUS_TOOL_REF = re.compile(r"(ce|cpage|cmeta):([0-9a-f]{32})")
_CORPUS_SEARCH_REF = re.compile(r"eref:([0-9a-f]{64}):(0|[1-9][0-9]{0,3})")

_MARKET_REF = re.compile(r"(mref|wref):([0-9a-f]{32})")
#: A host-recorded date must be exactly ``YYYY-MM-DD``: patching a sliced value
#: lets junk suffixes or unpadded months become a "known" publication date.
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: A prefix is not a credential: ``mref`` may only be backed by a market-data
#: tool and ``wref`` only by the watch snapshot. A shared tool allowlist would
#: let one authenticate the other.
_MARKET_TOOLS = {
    "mref": frozenset({"market_quote", "market_history", "market_index_activity"}),
    "wref": frozenset({"get_watch_targets"}),
}


def _read_receipt_bytes(state: SourceState, subdir: str, name: str, limit: int) -> bytes:
    state.check_cancelled()
    try:
        parent = safe_fs.open_chain(state.trees.run_dir, ("run", "corpus", subdir))
    except OSError as exc:
        raise _fail("source_not_found") from exc
    try:
        raw = safe_fs.read_child(parent, name, limit)
    except OSError as exc:
        raise _fail("source_not_found") from exc
    finally:
        os.close(parent)
    state.scan.charge(len(raw))
    state.check_cancelled()
    return raw


def _read_corpus_receipt(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    from plugins.corpus import search_refs, tool_refs
    from plugins.corpus.search_refs import SearchReferenceError
    from plugins.corpus.tool_refs import ToolReferenceError

    ref = selection["ref"] or ""
    if _MARKET_REF.fullmatch(ref):
        # The bytes exist, just not under this kind. Name the right kind once
        # instead of letting the model keep relabelling the same ref.
        raise _fail("source_not_supported", REASON_MARKET_KIND)
    if ref.startswith(("http://", "https://", "web:", "web_ref:")):
        raise _fail("source_not_supported", REASON_WEB)
    if (tool_match := _CORPUS_TOOL_REF.fullmatch(ref)) is not None:
        raw = _read_receipt_bytes(state, "tool-refs", tool_match[2] + ".json", 1_000_000)
        try:
            value = tool_refs.parse_receipt(
                ref, raw, kind=tool_match[1], expected_target=state.corpus_target
            )
        except ToolReferenceError as exc:
            raise _fail("source_not_found") from exc
    elif _CORPUS_SEARCH_REF.fullmatch(ref) is not None:
        digest = _CORPUS_SEARCH_REF.fullmatch(ref)[1]  # type: ignore[index]
        raw = _read_receipt_bytes(state, "search-refs", digest + ".json", 256_000)
        try:
            value = search_refs.parse_evidence_selection(
                ref, raw, expected_target=state.corpus_target
            )
        except SearchReferenceError as exc:
            raise _fail("source_not_found") from exc
    else:
        raise _fail("source_not_found")
    if not isinstance(value, dict):
        raise _fail("source_not_found")
    quote = value.get("quote")
    if not isinstance(quote, str) or not quote:
        raise _fail("source_not_found")
    data = quote.encode("utf-8")
    locator = {
        "mode": "full",
        "start": value.get("source_start"),
        "end": value.get("source_end"),
        "occurrence": None,
        "context_start": None,
        "context_end": None,
        "doc_id": value.get("doc_id"),
        "receipt_locator": value.get("locator"),
    }
    return SourceMaterial(
        ref=ref,
        label=f"corpus:{str(value.get('doc_id') or '')[:12]}",
        data=data,
        attests=("tool_receipt",),
        source_sha256=sha256_bytes(data),
        locator_override=locator,
        # An excerpt receipt carries no date unless the corpus recorded one.
        source_time=_corpus_source_time(value),
    )


def _read_market_bytes(state: SourceState, name: str) -> bytes:
    """Read one host-written receipt from this Run's ``run/market`` directory."""
    state.check_cancelled()
    try:
        parent = safe_fs.open_chain(state.trees.run_dir, ("run", "market"))
    except OSError as exc:
        raise _fail("source_not_found") from exc
    try:
        raw = safe_fs.read_child(parent, name, MAX_SCAN_BYTES)
    except OSError as exc:
        # Includes a symlinked receipt: the reader never follows links.
        raise _fail("source_not_found") from exc
    finally:
        os.close(parent)
    if len(raw) > MAX_SCAN_BYTES:
        raise _fail("source_too_large")
    state.scan.charge(len(raw))
    state.check_cancelled()
    return raw


def _corpus_source_time(value: dict[str, Any]) -> str:
    """The publication date a corpus receipt recorded, or ``unknown``.

    Only a reviewed/admission date is a publication date; a filename guess is
    not (``PUBLICATION_BASES``), and a model declaration never is. The receipt
    omits the field entirely today, so every excerpt reads ``unknown`` unless a
    writer recorded one — an honest gap rather than a reconstructed date.

    The whole value must be ``YYYY-MM-DD``: slicing the first ten characters
    would turn ``2026-10-27junk`` into a known date, and ``strptime`` alone
    accepts unpadded values such as ``2026-1-2``.
    """
    from plugins.corpus.publication_dates import PUBLICATION_BASES

    published = value.get("published")
    if value.get("published_basis") not in PUBLICATION_BASES or not isinstance(published, str):
        return "unknown"
    candidate = published.strip()
    if _ISO_DATE.fullmatch(candidate) is None:
        return "unknown"
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
    except ValueError:
        return "unknown"
    return candidate


def _receipt_source_time(as_of: Any) -> str:
    """``as_of`` -> ``YYYY-MM-DD`` or ``unknown``; never a file/range guess.

    Market receipts record a timestamp, so this parses the whole value instead
    of sharing the corpus date rule: a bare slicing would accept
    ``2026-10-27junk``, while ``2026-1-2T10:00:00`` is not an ISO timestamp.
    """
    if not isinstance(as_of, str):
        return "unknown"
    value = as_of.strip()
    if not value or _ISO_DATE.fullmatch(value[:10]) is None:
        return "unknown"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return "unknown"
    return parsed.date().isoformat()


def _read_market_receipt(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    """Resolve ``mref:``/``wref:`` to the bytes the host wrote for this Run.

    The receipt is host-produced and run-scoped; the ref is a lookup key here,
    never a path. The digest is recomputed with the writer's exact
    canonicalisation, so a partial write or a hand-edited result is refused.
    """
    ref = selection["ref"] or ""
    match = _MARKET_REF.fullmatch(ref)
    if match is None:
        raise _fail("source_not_found")
    prefix, key = match[1], match[2]
    raw = _read_market_bytes(state, f"{key}.json")
    # A broken encoding and a broken document are different failures: the frozen
    # contract names ``source_not_utf8``, so neither may collapse into "missing".
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise _fail("source_not_utf8") from exc
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise _fail("source_not_found") from exc
    if not isinstance(payload, dict):
        raise _fail("source_not_found")
    receipt = payload.get("receipt")
    result = payload.get("result")
    if not isinstance(receipt, dict) or not isinstance(result, dict):
        raise _fail("source_not_found")
    tool = receipt.get("tool")
    allowed = _MARKET_TOOLS[prefix]
    # ``tool`` is attacker-shaped (hand-edited receipt): require a string before
    # the allowlist lookup, or a JSON list raises ``TypeError`` instead of a code.
    if receipt.get("ref") != ref or not isinstance(tool, str) or tool not in allowed:
        raise _fail("source_not_found")
    symbols = receipt.get("symbols")
    if not isinstance(symbols, list) or not all(isinstance(item, str) for item in symbols):
        raise _fail("source_not_found")

    # Same canonical form as ``plugins/market/evidence.py::_record``.
    text = json.dumps(result, ensure_ascii=False, sort_keys=True)
    data = text.encode("utf-8")
    if receipt.get("sha256") != sha256_bytes(data):
        raise _fail("source_digest_mismatch")
    if selection["mode"] == "full" and len(data) > MAX_MARKET_RECEIPT_FULL_BYTES:
        raise _fail("source_too_large", REASON_RECEIPT_QUOTE)
    return SourceMaterial(
        ref=ref,
        label=f"market:{tool}",
        data=data,
        attests=("tool_receipt",),
        source_sha256=sha256_bytes(data),
        source_time=_receipt_source_time(receipt.get("as_of")),
    )


_READERS = {
    "handoff": _read_handoff,
    "output": _read_output,
    "inbox": _read_inbox,
    "recovery": _read_recovery,
    "inherited": _read_inherited,
    "corpus_receipt": _read_corpus_receipt,
    "market_receipt": _read_market_receipt,
}


def read_source(selection: dict[str, Any], state: SourceState) -> SourceMaterial:
    """Resolve one normalized selection to authorized bytes and provenance."""
    reader = _READERS.get(str(selection.get("source_kind")))
    if reader is None:
        raise _fail("invalid_selection")
    return reader(selection, state)


def digest_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = [
    "HANDOFF_PREFIX",
    "INHERITED_PREFIX",
    "MAX_SCAN_BYTES",
    "InboxFact",
    "PrepareCancelled",
    "RunTrees",
    "ScanBudget",
    "SourceState",
    "digest_of",
    "load_inherited",
    "read_source",
]
