"""A queued collaboration cannot lose its protocol when the feature is disabled."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event

from server import store
from server.config import get_config
from server.orchestrator import Orchestrator
from server.super_link.contracts import CollaborationError
from tests.test_super_link_handoff_host import case as _case
from tests.test_super_link_handoff_host import correction

case = _case


async def test_disabled_feature_rejects_an_already_queued_collaboration(case, monkeypatch):
    _, _, run_id = await correction(case)
    monkeypatch.setattr(get_config(), "super_link_enabled", False)
    orchestrator = Orchestrator()
    credentials = AsyncMock(side_effect=AssertionError("worker preparation reached"))
    monkeypatch.setattr(orchestrator, "_resolve_llm_env", credentials)
    with pytest.raises(CollaborationError, match="super_link_disabled"):
        await orchestrator._launch(str(run_id), {})
    credentials.assert_not_awaited()


async def test_disabled_plain_launch_never_reads_optional_tables(monkeypatch):
    import uuid

    await store.init_db()
    monkeypatch.setattr(get_config(), "super_link_enabled", False)
    statements = []

    def collect(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    engine = store.get_engine().sync_engine
    event.listen(engine, "before_cursor_execute", collect)
    orchestrator = Orchestrator()
    monkeypatch.setattr(
        orchestrator, "_resolve_llm_env", AsyncMock(side_effect=RuntimeError("plain path reached"))
    )
    try:
        with pytest.raises(RuntimeError, match="plain path reached"):
            await orchestrator._launch(str(uuid.uuid4()), {})
    finally:
        event.remove(engine, "before_cursor_execute", collect)
    assert not any("super_link_" in query.lower() for query in statements)
