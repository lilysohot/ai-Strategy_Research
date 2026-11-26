"""Shared test fixtures.

One rule is enforced here, globally: **no test may touch the storage the server
is configured to use** — neither its database nor its run-data root.

``SERVER_DATABASE_URL`` points at PostgreSQL, and several server tests build
their client without switching it — before this fixture existed they created
tables and registered users in the real business database, and failed once
``create_all`` hit a schema that was already in use. Forcing an isolated SQLite
file per test makes that impossible no matter what an individual test forgets
to do; a test that wants a different database can still set
``cfg.database_url`` itself (the value is restored afterwards either way).

``runs_root`` needed the same treatment (2026-10-01): the worker-spawning e2e
files (``test_web_m1``, ``test_upload_t210``, ``test_stop_t28``, …) submit runs
whose directories land under the *configured* root while their database rows go
to the throwaway SQLite — twenty-six orphan directories accumulated in the real
data root in one day, the same residue class F01 had already pruned once. Tests
that redirect ``runs_root`` themselves keep working; their monkeypatch simply
re-points the value this fixture set.
"""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _isolated_ocr_service(monkeypatch):
    """Production .env must never opt offline tests into real OCR requests."""
    monkeypatch.setenv("CORPUS_LOCAL_OCR_ENABLED", "0")
    for key in (
        "CORPUS_LOCAL_OCR_RELEASE",
        "READDOC_LOCAL_OCR_RELEASE",
        "READDOC_OCR_URL",
        "READDOC_OCR_KEY",
    ):
        monkeypatch.setenv(key, "")


@pytest.fixture(autouse=True)
def _isolated_search_receipts(tmp_path, monkeypatch):
    """Search serialization must never write receipts into the live corpus cache."""
    monkeypatch.setenv("CORPUS_SEARCH_REF_ROOT", str(tmp_path / "search-receipts"))
    monkeypatch.setenv("CORPUS_TOOL_REF_ROOT", str(tmp_path / "tool-receipts"))


@pytest.fixture(autouse=True)
def _pin_legacy_navigation_for_regressions(monkeypatch):
    """Regression tests target the first-step ``corpus-visible-v1`` projection.

    Navigation is the product default now, so offline regressions opt out
    explicitly. Navigation-specific tests override this with ``on``.
    """
    monkeypatch.setenv("CORPUS_NAVIGATION_MODE", "off")


@pytest.fixture(autouse=True)
async def _isolated_database(tmp_path, monkeypatch):
    """Point the server store at a throwaway SQLite file for every test."""
    try:
        from server.config import get_config
        from server.store import reset_engine
    except ImportError:
        # The web dependency group is not installed: nothing server-side can
        # run, so there is no database to isolate.
        yield
        return

    cfg = get_config()
    # Existing API fixtures create isolated test users through registration.
    # Production defaults stay closed; registration-policy tests override this.
    monkeypatch.setattr(cfg, "registration_enabled", True)
    # Local deployment switches must never silently opt a test into background
    # monitoring. Pipeline tests explicitly enable the mode they exercise.
    monkeypatch.setattr(cfg, "monitor_enabled", False)
    monkeypatch.setattr(cfg, "monitor_streams_enabled", False)
    monkeypatch.setattr(cfg, "auto_enabled", False)
    monkeypatch.setattr(cfg, "super_link_enabled", False)
    # The delivery evidence contract is a deployment switch as well: pin the
    # legacy default so a developer's .env (``contract=3``) cannot turn a v1/v2
    # regression into a ``evidence_contract_required`` failure. v3 tests set the
    # frozen version themselves before dispatching a Run.
    monkeypatch.setattr(cfg, "super_link_evidence_contract", 0)
    # The reviewer input budget needs a declared capacity; tests pin one so a
    # missing knob cannot silently disable the guard. Tests that exercise the
    # "capacity unknown" branch clear it themselves.
    monkeypatch.setattr(cfg, "super_link_inspector_max_input_tokens", 229_376)
    saved_db = cfg.database_url
    saved_runs_root = cfg.runs_root
    saved_env = os.environ.get("SERVER_RUNS_ROOT")
    cfg.database_url = f"sqlite+aiosqlite:///{tmp_path / 'isolated.db'}"
    cfg.runs_root = tmp_path / "runs"
    # The worker is a SEPARATE process and re-derives its run directory from its
    # own environment (server/worker.py calls run_dir_for itself), so mutating
    # this process's config object cannot reach it — the redirect has to travel
    # through SERVER_RUNS_ROOT, the same variable a real deployment sets, which
    # the spawned worker inherits. This is the config-across-processes rule from
    # web-storage-validation-environment.md §4.
    os.environ["SERVER_RUNS_ROOT"] = str(cfg.runs_root)
    await reset_engine()
    try:
        yield
    finally:
        cfg.database_url = saved_db
        cfg.runs_root = saved_runs_root
        if saved_env is None:
            os.environ.pop("SERVER_RUNS_ROOT", None)
        else:
            os.environ["SERVER_RUNS_ROOT"] = saved_env
        await reset_engine()


@pytest.fixture(autouse=True)
def _no_real_llm_egress(monkeypatch):
    """Keep every test's worker pointed at a local endpoint, or fail first.

    The worker is a separate process and re-resolves its provider from the
    server's configuration, so a test's own ``monkeypatch.setenv`` never reached
    it: on 2026-11-17 two integration tests that believed they were talking to
    ``MockLLMServer`` spent 18,878 input tokens at the production gateway. With
    this flag set, any client that would send to a non-loopback host raises before
    the request leaves the process.
    """
    monkeypatch.setenv("FRONTIER_LLM_LOCAL_ONLY", "1")
