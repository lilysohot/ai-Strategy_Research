"""Thin RPC for host-prepared evidence; no file IO, hashing or database access.

The host owns authorization, byte reads and digests. This tool only forwards the
model's explicit selection through the authenticated channel and returns the
host's answer verbatim, so nothing the model writes can become evidence.
"""

from __future__ import annotations

from typing import Any

from frontier_agent.core.tool import tool
from plugins.tools.super_link import _call_channel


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

    Args:
        package_key: 本次准备的 UUID；网络失败重试沿用同一个值与相同选择。
        declaration: materials_support / independent_verification / no_material_facts。
        selections: 1—4 项；每项含 source_kind、material_type、supports，
            mode=quote 时含逐字 quote；可选 ref、message_id、occurrence、
            context_chars(默认200)、title、source_time。
        note: 不超过500字，说明这些材料的用途与局限，会进入审核输入。
    """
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
