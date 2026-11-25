"""Enabled collaboration must not serve a partially upgraded schema."""

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from server import readiness, store
from server.config import get_config
from server.super_link.models import Base

_HEAD = object()


def _current_head() -> str:
    """The migration head the shipped versions directory actually declares.

    Derived, never hard-coded: a fixture pinned to an old revision turns every
    readiness test red the moment a migration lands.
    """
    graph = readiness.migration_graph(
        Path(readiness.__file__).parent / "super_link" / "alembic" / "versions"
    )
    parents = {parent for downs in graph.values() for parent in downs}
    heads = sorted(set(graph) - parents)
    assert len(heads) == 1
    return heads[0]


async def seed(monkeypatch, *, revision=_HEAD):
    revision = _current_head() if revision is _HEAD else revision
    await store.init_db()
    async with store.get_engine().begin() as c:
        await c.run_sync(Base.metadata.create_all)
        await c.execute(text("CREATE TABLE super_link_alembic_version (version_num VARCHAR(64))"))
        if revision is not None:
            await c.execute(
                text("INSERT INTO super_link_alembic_version VALUES (:revision)"),
                {"revision": revision},
            )
    monkeypatch.setattr(get_config(), "super_link_enabled", True)


async def test_enabled_old_optional_revision_is_not_ready(monkeypatch):
    await seed(monkeypatch, revision="sl_0006_events")
    verdict = await readiness.storage_readiness()
    assert not verdict.ok
    assert verdict.reasons == ("super_link_schema_behind",)
    with pytest.raises(readiness.StorageNotReadyError, match=r"super_link/alembic\.ini"):
        readiness.enforce_startup_readiness(verdict, debug=False)


@pytest.mark.parametrize("column", ["evidence_declaration", "evidence_version"])
async def test_head_stamp_cannot_hide_missing_columns(monkeypatch, column):
    await seed(monkeypatch)
    table = (
        "super_link_messages" if column == "evidence_declaration" else "super_link_finalizations"
    )
    async with store.get_engine().begin() as c:
        await c.execute(text(f'ALTER TABLE "{table}" DROP COLUMN "{column}"'))
    verdict = await readiness.storage_readiness()
    assert not verdict.ok
    assert verdict.reasons == ("super_link_schema_missing",)
    assert f"{table}.{column}" in verdict.detail["super_link_missing_columns"]
    from server.app import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/healthz")).status_code == 200
        response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["reasons"] == ["super_link_schema_missing"]
    assert column not in response.text


async def test_complete_optional_schema_is_ready(monkeypatch):
    await seed(monkeypatch)
    assert (await readiness.storage_readiness()).ok


async def test_feature_disabled_does_not_require_optional_schema(monkeypatch):
    await store.init_db()
    monkeypatch.setattr(get_config(), "super_link_enabled", False)
    assert (await readiness.storage_readiness()).ok


async def test_enabled_missing_table_fails(monkeypatch):
    await seed(monkeypatch)
    async with store.get_engine().begin() as c:
        await c.execute(text("DROP TABLE super_link_evidence_prepare_budget"))
    verdict = await readiness.storage_readiness()
    assert not verdict.ok
    assert "super_link_evidence_prepare_budget" in verdict.detail["super_link_missing_tables"]


@pytest.mark.parametrize("revision", [None, "sl_unknown_future"])
async def test_empty_or_unknown_revision_fails(monkeypatch, revision):
    await seed(monkeypatch, revision=revision)
    assert not (await readiness.storage_readiness()).ok
