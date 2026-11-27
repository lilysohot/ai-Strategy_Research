"""Team board adapter for the optional, host-owned handoff obligation."""

from __future__ import annotations

from typing import Any

from frontier_agent.core.execution_context import get_current_execution_scope
from plugins.tools.task_board import add_task, snapshot_tasks, update_task
from workflows._shared.handoff import current_handoff

BOARD_KEY = "handoff_board_task_id"


async def ensure_handoff_task() -> None:
    c = current_handoff()
    scope = get_current_execution_scope()
    if c is None or not c.required or scope is None or scope.metadata.get(BOARD_KEY):
        return
    before = {task["id"] for task in snapshot_tasks(scope.task_id)}
    await add_task.func(
        [
            {
                "description": "Resolve this run's formal handoff using a host receipt or explicit decision",
                "kind": "delivery",
                "done_when": "The host confirms registration, explicit end, or recorded objection",
            }
        ]
    )
    created = [task["id"] for task in snapshot_tasks(scope.task_id) if task["id"] not in before]
    if len(created) != 1:
        raise ValueError("handoff_board_binding_failed")
    scope.metadata[BOARD_KEY] = created[0]


def handoff_dispositions(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Never reinterpret arbitrary model-created delivery/file tasks as the contract."""
    c = current_handoff()
    scope = get_current_execution_scope()
    if c is None or not c.required or scope is None:
        return items
    if not c.resolved and not c.exhausted and not c.prompts_exhausted:
        raise ValueError("handoff_pending: register or record an explicit end/objection first")
    task_id = scope.metadata.get(BOARD_KEY)
    if not task_id:
        raise ValueError("handoff_board_binding_missing")
    filtered = [item for item in items if item.get("id") != task_id]
    if c.resolved and c.status.outcome == "registered":
        return [
            *filtered,
            {"id": task_id, "resolution": "resolved", "notes": "Host receipt confirmed"},
        ]
    reason = c.status.reason or c.error or "No confirmed formal handoff before the run budget ended"
    return [*filtered, {"id": task_id, "resolution": "blocked", "notes": reason, "gap": reason}]


async def settle_bare_text_handoff() -> None:
    c = current_handoff()
    if c is not None and c.required:
        receipt = await update_task.func(handoff_dispositions([]))
        if receipt.startswith("Error:") or "\nerrors:" in receipt:
            raise ValueError("handoff_disposition_failed")
