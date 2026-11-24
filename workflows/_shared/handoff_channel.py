"""Worker-side adapter. No server imports, DB credentials or model-result parsing."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from plugins.tools.super_link import exchange_channel
from workflows._shared.handoff import HandoffContract, HandoffController

#: Every delivered Run gets these; they predate the evidence contract.
SUPER_LINK_TOOL_NAMES = ("register_super_link_delivery", "read_super_link_inbox")


def super_link_tool_names(channel: str | None, *, handoff_required: bool) -> list[str]:
    """Super-link tools this Run may hold, in the order the worker appends them.

    A legacy socket keeps exactly its existing surface: registration and inbox
    always, handoff resolution only when an obligation actually exists, and
    nothing v3 unless the host advertised ``evidence_version >= 3`` (offering
    ``prepare_super_link_evidence`` without it would advertise an operation the
    channel then refuses). An absent channel adds nothing at all.
    """
    if not channel:
        return []
    try:
        connection: Any = json.loads(channel)
    except (TypeError, ValueError):
        connection = {}
    if not isinstance(connection, dict):
        connection = {}
    names = list(SUPER_LINK_TOOL_NAMES)
    if int(connection.get("evidence_version") or 0) >= 3:
        names.append("prepare_super_link_evidence")
    if handoff_required:
        names.append("resolve_super_link_handoff")
    return names


class ChannelHandoffPort:
    def __init__(self, connection: dict[str, Any]) -> None:
        self._connection = dict(connection)

    async def snapshot(self) -> dict[str, Any]:
        value = json.loads(await exchange_channel(self._connection, "handoff_status", {}))
        if not isinstance(value, dict):
            raise ValueError("invalid_handoff_snapshot")
        return value


async def load_handoff_channel(
    channel: str | None,
    *,
    run_id: str,
    role: str,
) -> HandoffController | None:
    """Only a host-advertised version enables the new protocol (task 04).

    Legacy sockets omit handoff_version and retain their existing behavior.
    Advertising an unknown/broken contract is an error, never a legacy fallback.
    """
    if not channel:
        return None
    connection = json.loads(channel)
    if "handoff_version" not in connection:
        return None
    if type(connection["handoff_version"]) is not int or connection["handoff_version"] != 1:
        raise ValueError("unknown_handoff_contract_version")
    payload = json.loads(await exchange_channel(connection, "handoff_contract", {}))
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise ValueError("handoff_contract_unavailable")
    contract = HandoffContract.model_validate(payload.get("contract"))
    if contract.run_id != UUID(run_id) or contract.role != role:
        raise ValueError("contract_binding_mismatch")
    controller = HandoffController(
        contract,
        ChannelHandoffPort(connection),
        evidence_version=int(connection.get("evidence_version") or 0),
    )
    controller.accept(payload)
    return controller
