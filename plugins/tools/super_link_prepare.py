"""Thin RPC for host-prepared evidence; no file IO, hashing or database access.

The host owns authorization, byte reads and digests. This tool only forwards the
model's explicit selection through the authenticated channel and returns the
host's answer verbatim, so nothing the model writes can become evidence.

The vocabularies below mirror ``server/super_link/evidence.py``; the plugins layer
must not import the server, so they are repeated here and checked locally. A call
the host would refuse -- an invented ``source_kind`` such as ``url``, or a
``material_type`` that does not exist -- now fails before it spends one of the
Run's six preparation attempts, instead of being discovered only after the host
rejects it.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from frontier_agent.core.tool import tool
from plugins.tools.super_link import _call_channel

#: Keep in sync with ``SOURCE_KINDS`` / ``MATERIAL_TYPES`` / ``MODES`` /
#: ``DECLARATIONS`` and the per-field limits in ``server/super_link/evidence.py``.
_SOURCE_KINDS = frozenset(
    {"handoff", "output", "inbox", "recovery", "inherited", "corpus_receipt", "market_receipt"}
)
_MATERIAL_TYPES = frozenset({"original", "excerpt", "tool_receipt_fragment", "research_synthesis"})
_MODES = frozenset({"full", "quote"})
_DECLARATIONS = frozenset({"materials_support", "independent_verification", "no_material_facts"})
_MAX_ITEMS = 4
_MAX_NOTE_CHARS = 500
_MAX_TITLE_CHARS = 80
_MAX_SUPPORTS_CHARS = 300
_MAX_REF_CHARS = 500
_CONTEXT_CHARS_MAX = 400


def _error(code: str) -> str:
    return json.dumps({"ok": False, "error": code})


def _one_of(value: Any, allowed: frozenset[str]) -> bool:
    return isinstance(value, str) and value in allowed


def _selection_error(raw: Any) -> str | None:
    """Stable code for one unusable selection, or ``None``.

    Mirrors ``normalize_selection`` on the host: unknown keys are ignored (the
    host ignores them too), while every field the host reads must pass its type,
    length and vocabulary check. Being stricter here would refuse a call the
    host accepts, so only real refusals are reproduced.
    """
    if not isinstance(raw, dict):
        return "invalid_selection"
    source_kind = raw.get("source_kind")
    if not _one_of(source_kind, _SOURCE_KINDS):
        return "invalid_selection"

    ref = raw.get("ref")
    if ref is not None and (not isinstance(ref, str) or len(ref) > _MAX_REF_CHARS):
        return "invalid_selection"

    message_id = raw.get("message_id")
    if message_id is not None:
        if not isinstance(message_id, str):
            return "invalid_selection"
        try:
            uuid.UUID(message_id)
        except ValueError:
            return "invalid_selection"
    if source_kind == "inbox" and message_id is None:
        return "invalid_selection"

    mode = raw.get("mode")
    if mode is not None and not _one_of(mode, _MODES):
        return "invalid_selection"
    if (mode or "full") == "quote":
        quote = raw.get("quote")
        if not isinstance(quote, str) or not quote:
            return "invalid_selection"

    occurrence = raw.get("occurrence")
    if occurrence is not None and (
        not isinstance(occurrence, int) or isinstance(occurrence, bool) or occurrence < 0
    ):
        return "invalid_selection"

    context_chars = raw.get("context_chars")
    if context_chars is not None and (
        not isinstance(context_chars, int)
        or isinstance(context_chars, bool)
        or not 0 <= context_chars <= _CONTEXT_CHARS_MAX
    ):
        return "invalid_selection"

    material_type = raw.get("material_type")
    if material_type is not None and not _one_of(material_type, _MATERIAL_TYPES):
        return "invalid_selection"
    if material_type is not None:
        effective_type = material_type
    elif source_kind == "handoff":
        effective_type = "research_synthesis"
    elif source_kind in {"corpus_receipt", "market_receipt"}:
        effective_type = "tool_receipt_fragment"
    else:
        effective_type = "original"
    if source_kind in {"corpus_receipt", "market_receipt"} and (
        effective_type != "tool_receipt_fragment"
    ):
        return "material_type_conflict"
    if source_kind == "output" and effective_type == "tool_receipt_fragment":
        return "material_type_conflict"

    title = raw.get("title")
    if title is not None and (not isinstance(title, str) or len(title) > _MAX_TITLE_CHARS):
        return "invalid_selection"

    supports = raw.get("supports")
    if not isinstance(supports, str) or len(supports) > _MAX_SUPPORTS_CHARS:
        return "invalid_selection"
    if not " ".join(supports.split()):
        return "invalid_selection"

    source_time = raw.get("source_time")
    if source_time is not None:
        if not isinstance(source_time, str):
            return "invalid_selection"
        if source_time != "unknown":
            try:
                datetime.strptime(source_time, "%Y-%m-%d")
            except ValueError:
                return "invalid_selection"
    return None


def _request_error(declaration: Any, note: Any, selections: Any) -> str | None:
    if not isinstance(declaration, str) or declaration not in _DECLARATIONS:
        return "evidence_declaration_invalid"
    if not isinstance(note, str) or len(note) > _MAX_NOTE_CHARS:
        return "invalid_selection"
    if not isinstance(selections, list) or not selections:
        return "invalid_selection"
    if len(selections) > _MAX_ITEMS:
        return "evidence_items_exceeded"
    for raw in selections:
        code = _selection_error(raw)
        if code is not None:
            return code
    return None


@tool
async def prepare_super_link_evidence(
    package_key: str,
    declaration: str,
    selections: list[dict[str, Any]],
    note: str = "",
) -> str:
    """准备一份受控证据包；准备不等于登记、发布或通过检查。

    仅当前主 Agent 使用。先明确要支持哪些正文判断，再逐项点名来源与定位：
    宿主只读取你点名的片段及其两侧上下文，不会搜索、递归抓取或改写正文。
    同一 package_key 重试必须保持完全相同的选择；要换材料就换新的 package_key。
    成功返回 package_id/package_version/package_digest 与逐项来源标签；
    登记时用这三个值引用该包。失败返回稳定错误码和少量定位信息。
    本 Run 最多准备 4 个包、最多 6 次尝试（失败也计数），超时 12 秒。

    Args:
        package_key: 本次准备的 UUID；网络失败重试沿用同一个值与相同选择。
        declaration: materials_support / independent_verification / no_material_facts。
            正文含具体事实、数字、日期或外部引用时必须用 materials_support。
        selections: 1—4 项；每项的 source_kind 只能是
            handoff / output / inbox / recovery / inherited / corpus_receipt / market_receipt，
            material_type 只能是
            original / excerpt / tool_receipt_fragment / research_synthesis
            （corpus_receipt 与 market_receipt 只接受 tool_receipt_fragment，省略时按此处理）。
            supports 为必填短句（≤300字），说明该材料支持哪一条判断。
            mode=quote 时必填逐字 quote（必须与来源原文完全一致，不得改写）；
            ref 为来源路径，不超过500字；inbox 必须给 message_id。
            market_receipt 只接受本 Run 的 mref:<32hex>（行情）或 wref:<32hex>（监控快照）；
            mref/wref 不能填进 corpus_receipt/recovery，也不要另写文件冒充回执。
            它的 source_time 由宿主从回执 as_of 推导（缺失即 unknown，传入值被忽略）；
            mode=full 仅在回执文本 ≤8192 字节时可用，超出改用 mode=quote。
            可选 occurrence（同一引文多处出现时指定第几处）、
            context_chars（默认200，最大400）、title（≤80字）、source_time（YYYY-MM-DD）。
        note: 不超过500字，说明这些材料的用途与局限，会进入审核输入。
    """
    code = _request_error(declaration, note, selections)
    if code is not None:
        return _error(code)
    return await _call_channel(
        "prepare_evidence",
        {
            "package_key": package_key,
            "declaration": declaration,
            "selections": selections,
            "note": note,
        },
    )


__all__ = ["prepare_super_link_evidence"]
