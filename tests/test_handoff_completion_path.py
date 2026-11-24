"""The real completion tools must obey the same gate as the observer.

An observer that merely returns ``None`` proves nothing: ``deliver_answer`` and the
single-role window decide on their own. These tests call the real tools.
"""

from uuid import uuid4

import pytest

from frontier_agent.core.execution_context import (
    ExecutionScope,
    get_current_execution_scope,
    reset_current_execution_scope,
    set_current_execution_scope,
)
from plugins.tools.task_board import snapshot_tasks
from tests.test_handoff_controller import HostPort, contract_data, scope_for
from tests.test_team_atomic_delivery import delivery_run as _delivery_run  # noqa: F401
from tests.test_team_atomic_delivery import prepare, turn_context
from workflows._shared.handoff import (
    HANDOFF_KEY,
    HandoffContract,
    HandoffController,
    HandoffObserver,
)
from workflows.agent_team.delivery import deliver_answer
from workflows.agent_team.handoff import BOARD_KEY, ensure_handoff_task


@pytest.fixture
def delivery_run(_delivery_run):  # noqa: F811
    """Re-export the team delivery scope under its canonical name."""
    yield _delivery_run


def attach(scope, *, evidence_version=3):
    """Put a team-bound controller into a scope the real delivery tool accepts."""
    contract = HandoffContract(**contract_data("team", "revision"))
    port = HostPort(contract)
    controller = HandoffController(contract, port, evidence_version=evidence_version)
    controller.bind(scope.task_id, str(contract.run_id), controller.role_id)
    nested = ExecutionScope(
        task_id=scope.task_id,
        role_id=controller.role_id,
        metadata={**scope.metadata, HANDOFF_KEY: controller},
    )
    return controller, port, nested


async def enter(scope, *, evidence_version=3):
    """Activate the team scope with the host-owned handoff task on the board."""
    controller, port, nested = attach(scope, evidence_version=evidence_version)
    token = set_current_execution_scope(nested)
    await ensure_handoff_task()
    return controller, port, token


def end(port, reason="Evidence cannot be satisfied within the budget"):
    port.payload["status"] = {
        "outcome": "ended",
        "outcome_version": 2,
        "decision_key": str(uuid4()),
        "reason": reason,
    }


SUBMISSION = {
    "content": "The independently checked amount is 50.",
    "updates": [
        {"id": "t1", "resolution": "resolved", "notes": "Recomputed"},
        {"id": "t2", "resolution": "resolved", "notes": "Delivered"},
    ],
}


async def test_team_delivery_refuses_while_the_obligation_is_pending(delivery_run):
    bus, _ = delivery_run
    await prepare(bus)
    _controller, _port, token = await enter(get_current_execution_scope())
    try:
        with pytest.raises(ValueError, match="handoff_pending"):
            await deliver_answer.func(**SUBMISSION)
    finally:
        reset_current_execution_scope(token)


async def test_stopped_preparation_does_not_unlock_team_delivery(delivery_run):
    """Budget/pause ends preparation, not the obligation."""
    bus, _ = delivery_run
    await prepare(bus)
    controller, _port, token = await enter(get_current_execution_scope())
    controller.prepare_blocked = "prepare_budget_exhausted"
    try:
        with pytest.raises(ValueError, match="handoff_pending"):
            await deliver_answer.func(**SUBMISSION)
        observer = HandoffObserver(controller, team=True)
        ctx = turn_context(turn=1, max_turns=20)
        assert await observer.on_tool_call(ctx, {"name": "deliver_answer"}) is not None
        # The legal exit stays open: a host-confirmed end closes the obligation.
        assert await observer.on_tool_call(ctx, {"name": "resolve_super_link_handoff"}) is None
    finally:
        reset_current_execution_scope(token)


async def test_bounded_exhaustion_allows_prose_and_stays_unconfirmed(delivery_run):
    """When the host cannot be reached, the bounded path ends the window."""
    bus, _ = delivery_run
    await prepare(bus)
    controller, _port, token = await enter(get_current_execution_scope())
    board_task = get_current_execution_scope().metadata[BOARD_KEY]
    controller.exhausted = True
    try:
        accepted = await deliver_answer.func(**SUBMISSION)
        assert accepted
        tasks = {task["id"]: task for task in snapshot_tasks("run")}
    finally:
        reset_current_execution_scope(token)
    assert controller.resolved is False
    assert controller.result()["outcome"] == "missing"
    assert controller.result()["error_code"] == "handoff_not_resolved"
    # The un-delivered state is explicit on the board, not silently resolved.
    assert tasks[board_task]["resolution"] == "blocked"
    assert tasks[board_task]["gap"]


async def test_host_confirmed_end_unlocks_team_delivery(delivery_run):
    bus, _ = delivery_run
    await prepare(bus)
    controller, port, token = await enter(get_current_execution_scope())
    board_task = get_current_execution_scope().metadata[BOARD_KEY]
    end(port)
    await controller.refresh()
    assert controller.resolved is True
    try:
        accepted = await deliver_answer.func(**SUBMISSION)
        assert accepted
        tasks = {task["id"]: task for task in snapshot_tasks("run")}
    finally:
        reset_current_execution_scope(token)
    assert tasks[board_task]["resolution"] == "blocked"
    assert "budget" in tasks[board_task]["gap"]
    assert controller.result()["outcome"] == "ended"


async def test_single_window_closes_on_a_confirmed_receipt():
    """Single has no delivery tool: the window closes so only prose can follow."""
    contract = HandoffContract(**contract_data("single", "reply"))
    port = HostPort(contract)
    controller = HandoffController(contract, port, evidence_version=3)
    controller.bind("main", str(contract.run_id), controller.role_id)
    observer = HandoffObserver(controller, team=False)
    ctx = turn_context(turn=1, max_turns=20)

    with scope_for(controller):
        assert await observer.on_tool_call(ctx, {"name": "web_search"}) is None
        port.register()
        await controller.refresh()

    with scope_for(controller):
        controller.requested = True
        closed = await observer.on_tool_call(ctx, {"name": "web_search"})
    assert closed is not None and closed.skip_is_error
    assert controller.result()["outcome"] == "registered"
    assert controller.result()["persisted"] is True
