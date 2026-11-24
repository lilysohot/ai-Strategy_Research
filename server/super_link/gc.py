"""GC lane for prepared evidence packages (design §6.4).

Two rules keep this safe:

* a package directory is touched only through descriptor-walked paths, so a
  symlinked ``superlink-evidence`` (or one of its entries) is never followed;
* ``registered`` packages are skipped outright and rows still ``fixed`` inside
  their 24h retry window are kept, so a live prepare or a retryable package is
  never deleted. Only orphaned ages, ``discarded`` rows and stale staging go.

``started`` attempts are audited to ``timeout`` here: the credit was committed in
phase 1b, so the audit records the outcome without refunding it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import stat
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from server import store
from server.config import get_config
from server.super_link import models as sl
from server.super_link import safe_fs

logger = logging.getLogger(__name__)

STARTED_TIMEOUT = timedelta(hours=1)
STAGING_TTL = timedelta(hours=1)
VERSION_TTL = timedelta(hours=24)
PACKAGE_TTL = timedelta(hours=24)
MAX_ROWS_PER_TICK = 500
LANE_INTERVAL_SECONDS = 600.0
STAGING_PREFIX = ".staging-"

_last_run = 0.0
# Rotates so a large runs root is fully covered across ticks. Runs never shrink
# to zero here (Run directories persists), so a fixed prefix would starve the tail.
_scan_cursor: str | None = None
_scan_root: str | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _entry_age(parent_fd: int, name: str, now: datetime) -> timedelta | None:
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError:
        return None
    return now - datetime.fromtimestamp(info.st_mtime, UTC)


def _remove_entry(parent_fd: int, name: str) -> bool:
    """Delete one directory entry without ever following a symlink."""
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        # Unlink the link itself; the target is out of bounds by definition.
        with contextlib.suppress(OSError):
            os.unlink(name, dir_fd=parent_fd)
            return True
        return False
    if not stat.S_ISDIR(info.st_mode):
        return False
    fd = None
    try:
        fd = safe_fs.child_dir(parent_fd, name)
        safe_fs.empty_dir(fd)
    except OSError:
        return False
    finally:
        if fd is not None:
            os.close(fd)
    with contextlib.suppress(OSError):
        os.rmdir(name, dir_fd=parent_fd)
        return True
    return False


async def _audit_started(now: datetime, stats: dict[str, int]) -> None:
    async with store.get_sessionmaker().begin() as session:
        rows = await session.scalars(
            select(sl.SuperLinkPrepareAttempt)
            .where(
                sl.SuperLinkPrepareAttempt.outcome == "started",
                sl.SuperLinkPrepareAttempt.finished_at.is_(None),
                sl.SuperLinkPrepareAttempt.started_at < now - STARTED_TIMEOUT,
            )
            .limit(MAX_ROWS_PER_TICK)
        )
        for row in rows:
            # Reserved-but-unknown means the process died; the credit stays spent.
            row.outcome, row.error_code, row.finished_at = "timeout", "prepare_timeout", now
            stats["audited_attempts"] += 1


async def _package_rows(run_ids: list[uuid.UUID]) -> dict[str, Any]:
    if not run_ids:
        return {}
    async with store.get_sessionmaker()() as session:
        rows = await session.scalars(
            select(sl.SuperLinkEvidencePackage).where(
                sl.SuperLinkEvidencePackage.source_run_id.in_(run_ids)
            )
        )
        return {str(row.id): row for row in rows}


def _cleanup_staging(package_fd: int, now: datetime, stats: dict[str, int]) -> None:
    for name in os.listdir(package_fd):
        if not name.startswith(STAGING_PREFIX):
            continue
        age = _entry_age(package_fd, name, now)
        if age is None or age <= STAGING_TTL:
            continue
        if _remove_entry(package_fd, name):
            stats["removed_staging"] += 1


def _cleanup_run(
    run_path: Path,
    run_id: uuid.UUID,
    rows: dict[str, Any],
    now: datetime,
    stats: dict[str, int],
    discard: list[uuid.UUID],
    delete_later: list[tuple[Path, str]],
) -> None:
    try:
        evidence_fd = safe_fs.open_chain(
            run_path, ("ws", "outputs", "scratch", "superlink-evidence")
        )
    except OSError:
        # Missing (never used) or symlinked: never traverse it.
        return
    try:
        for name in os.listdir(evidence_fd):
            info = None
            with contextlib.suppress(OSError):
                info = os.stat(name, dir_fd=evidence_fd, follow_symlinks=False)
            if info is None:
                continue
            if stat.S_ISLNK(info.st_mode):
                # A hostile link standing in for a package directory: drop the
                # link, keep the target.
                if _remove_entry(evidence_fd, name):
                    stats["removed_packages"] += 1
                continue
            if not stat.S_ISDIR(info.st_mode):
                continue
            age = now - datetime.fromtimestamp(info.st_mtime, UTC)
            row = rows.get(name)
            if row is not None and row.state == "registered":
                # Registered rows own the authoritative evidence text.
                continue
            if row is not None and row.state == "discarded":
                if _remove_entry(evidence_fd, name):
                    stats["removed_packages"] += 1
                continue
            if row is None:
                if age > VERSION_TTL:
                    if _remove_entry(evidence_fd, name):
                        stats["removed_packages"] += 1
                else:
                    package_fd = None
                    try:
                        package_fd = safe_fs.child_dir(evidence_fd, name)
                        _cleanup_staging(package_fd, now, stats)
                    except OSError:
                        pass
                    finally:
                        if package_fd is not None:
                            os.close(package_fd)
                continue
            created = _aware(row.created_at) or now
            if created < now - PACKAGE_TTL:
                # Fixed but never registered: discard the row first, delete after
                # the commit so a failure cannot leave a row pointing at nothing.
                discard.append(row.id)
                delete_later.append((run_path, name))
                continue
            package_fd = None
            try:
                package_fd = safe_fs.child_dir(evidence_fd, name)
                _cleanup_staging(package_fd, now, stats)
            except OSError:
                pass
            finally:
                if package_fd is not None:
                    os.close(package_fd)
    finally:
        os.close(evidence_fd)


def _list_run_dirs() -> list[tuple[Path, uuid.UUID]]:
    """Return the next window of Run directories, advancing a wraparound cursor.

    ``MAX_ROWS_PER_TICK`` bounds one pass, but the window must move: with a fixed
    prefix, every Run after the first window would never be visited because Run
    directories are not removed when their packages are cleaned.
    """
    global _scan_cursor, _scan_root
    root_path = Path(get_config().runs_root)
    root_key = str(root_path)
    if root_key != _scan_root:
        _scan_root, _scan_cursor = root_key, None
    found: list[tuple[str, Path, uuid.UUID]] = []
    try:
        entries = list(os.scandir(root_path))
    except OSError:
        return []
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_dir():
                continue
            found.append((entry.name, Path(entry.path), uuid.UUID(entry.name)))
        except (OSError, ValueError):
            continue
    found.sort(key=lambda item: item[0])
    if not found:
        return []
    start = 0
    if _scan_cursor is not None:
        for index, (name, _path, _run_id) in enumerate(found):
            if name > _scan_cursor:
                start = index
                break
        else:
            start = 0  # wrapped past the end: restart from the beginning
    window = (found[start:] + found[:start])[:MAX_ROWS_PER_TICK]
    if window:
        _scan_cursor = window[-1][0]
    return [(path, run_id) for _name, path, run_id in window]


async def _mark_discarded(package_ids: list[uuid.UUID], stats: dict[str, int]) -> set[str]:
    if not package_ids:
        return set()
    marked: set[str] = set()
    async with store.get_sessionmaker().begin() as session:
        rows = await session.scalars(
            select(sl.SuperLinkEvidencePackage)
            .where(sl.SuperLinkEvidencePackage.id.in_(package_ids))
            .with_for_update()
        )
        for row in rows:
            if row.state != "fixed" or row.message_id is not None:
                # A registration won the race: keep the files.
                continue
            row.state = "discarded"
            marked.add(str(row.id))
            stats["discarded_packages"] += 1
    return marked


async def cleanup_evidence_packages(*, now: datetime | None = None) -> dict[str, int]:
    """One GC pass; idempotent and safe to run while prepares are in flight."""
    moment = now or _now()
    stats = {
        "audited_attempts": 0,
        "discarded_packages": 0,
        "removed_packages": 0,
        "removed_staging": 0,
        "runs_scanned": 0,
    }
    await _audit_started(moment, stats)

    run_dirs = _list_run_dirs()
    rows = await _package_rows([run_id for _path, run_id in run_dirs])
    discard: list[uuid.UUID] = []
    delete_later: list[tuple[Path, str]] = []
    for run_path, run_id in run_dirs:
        stats["runs_scanned"] += 1
        _cleanup_run(run_path, run_id, rows, moment, stats, discard, delete_later)

    marked = await _mark_discarded(discard, stats)
    for run_path, name in delete_later:
        if name not in marked:
            continue
        try:
            evidence_fd = safe_fs.open_chain(
                run_path, ("ws", "outputs", "scratch", "superlink-evidence")
            )
        except OSError:
            continue
        try:
            if _remove_entry(evidence_fd, name):
                stats["removed_packages"] += 1
        finally:
            os.close(evidence_fd)
    return stats


async def run_cleanup_lane() -> dict[str, int] | None:
    """Throttled lane entry point for ``coordination_loop``."""
    global _last_run
    if time.monotonic() - _last_run < LANE_INTERVAL_SECONDS:
        return None
    _last_run = time.monotonic()
    stats = await cleanup_evidence_packages()
    if any(count for key, count in stats.items() if key != "runs_scanned"):
        logger.info("Super-link evidence GC: %s", stats)
    return stats


__all__ = [
    "LANE_INTERVAL_SECONDS",
    "PACKAGE_TTL",
    "STAGING_TTL",
    "STARTED_TIMEOUT",
    "VERSION_TTL",
    "cleanup_evidence_packages",
    "run_cleanup_lane",
]
