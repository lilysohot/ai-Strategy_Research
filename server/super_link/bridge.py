"""Dedicated parent-owned capability socket. No platform credentials reach workers."""

from __future__ import annotations

import asyncio
import json
import secrets
import uuid
from typing import Any

from server.super_link.contracts import CollaborationError
from server.super_link.handoff import (
    contract_from_worker,
    resolve_from_worker,
    status_from_worker,
)
from server.super_link.inbox import read_from_worker
from server.super_link.runtime import prepare_from_worker, register_from_worker

# Capability surface of one Run. A legacy socket simply never advertises the
# handoff version, so these operations are unreachable without a contract.
_HANDOFF_OPERATIONS = frozenset({"handoff_contract", "handoff_status", "resolve_handoff"})
_EVIDENCE_OPERATIONS = frozenset({"prepare_evidence"})
_OPERATIONS = {
    "register": register_from_worker,
    "read_inbox": read_from_worker,
    "prepare_evidence": prepare_from_worker,
    "handoff_contract": contract_from_worker,
    "handoff_status": status_from_worker,
    "resolve_handoff": resolve_from_worker,
}


class DeliveryBridge:
    def __init__(
        self,
        run_id: uuid.UUID,
        *,
        handoff_version: int | None = None,
        evidence_version: int | None = None,
    ) -> None:
        self.run_id = run_id
        self.handoff_version = handoff_version
        self.evidence_version = evidence_version
        self.address = f"frontier-super-link-{uuid.uuid4().hex}"
        self.token = secrets.token_urlsafe(32)
        self.server: asyncio.Server | None = None

    async def start(self) -> str:
        self.server = await asyncio.start_unix_server(
            self.handle, path="\0" + self.address, limit=524288
        )
        connection: dict[str, Any] = {"address": self.address, "token": self.token}
        if self.handoff_version is not None:
            # Only advertised after the host's table, transaction and RPC exist.
            connection["handoff_version"] = self.handoff_version
        if (self.evidence_version or 0) >= 3:
            connection["evidence_version"] = self.evidence_version
        return json.dumps(connection)

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        result = {"ok": False, "error": "delivery_channel_unavailable"}
        try:
            request = json.loads(await asyncio.wait_for(reader.readline(), timeout=5))
            if not secrets.compare_digest(str(request.get("token", "")), self.token):
                result = {"ok": False, "error": "delivery_access_denied"}
            else:
                operation = request.get("operation", "register")
                handler = _OPERATIONS.get(operation)
                if handler is None:
                    raise CollaborationError("unknown_delivery_operation")
                if operation in _HANDOFF_OPERATIONS and self.handoff_version != 1:
                    raise CollaborationError("unknown_delivery_operation")
                if operation in _EVIDENCE_OPERATIONS and (self.evidence_version or 0) < 3:
                    raise CollaborationError("unknown_delivery_operation")
                result = await asyncio.wait_for(handler(self.run_id, request["payload"]), 20)
        except CollaborationError as exc:
            result = {"ok": False, "error": str(exc)}
            if exc.detail:
                result["detail"] = exc.detail
        except Exception:
            # Never expose DB exceptions, SQL parameters or secrets.
            pass
        try:
            writer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
