"""Descriptor-bound filesystem access for Run-owned trees.

Every path here is reached by opening each component relative to an already open
directory with ``O_NOFOLLOW``. A symlink anywhere in the chain therefore fails
instead of redirecting the read or the write: resolving a path first and then
checking ``is_relative_to`` cannot do that, because the link has already been
followed by then.
"""

from __future__ import annotations

import contextlib
import os
import stat
from pathlib import Path

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_WRITE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)


def open_root(path: Path) -> int:
    """Open a directory that must itself be a real directory, not a symlink."""
    return os.open(path, _DIR_FLAGS)


def child_dir(parent_fd: int, name: str, *, create: bool = False) -> int:
    if create:
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, 0o755, dir_fd=parent_fd)
    return os.open(name, _DIR_FLAGS, dir_fd=parent_fd)


def open_chain(root: Path, parts: tuple[str, ...], *, create: bool = False) -> int:
    """Open ``root/parts...`` component by component, rejecting links."""
    fd = open_root(root)
    try:
        for part in parts:
            if part in {"", ".", ".."}:
                raise OSError("unsafe path component")
            child = child_dir(fd, part, create=create)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_child(parent_fd: int, name: str, limit: int) -> bytes:
    """Read one regular file relative to *parent_fd* without following links.

    ``O_NONBLOCK`` matters: opening a FIFO read-only blocks before any type
    check could run, so a hostile entry would stall the worker past its
    cancellation and timeout instead of being rejected.
    """
    fd = os.open(name, _READ_FLAGS, dir_fd=parent_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            return stream.read(limit + 1)
    finally:
        os.close(fd)


def write_child(parent_fd: int, name: str, data: bytes) -> None:
    """Write and seal one file; the mode is set on the descriptor, not the name."""
    fd = os.open(name, _WRITE_FLAGS, 0o600, dir_fd=parent_fd)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        # ``chmod(name, dir_fd=...)`` could hit a swapped-in symlink after the
        # name is re-resolved; fchmod touches the inode we actually wrote.
        os.fchmod(stream.fileno(), 0o444)


def empty_dir(fd: int) -> None:
    """Delete every entry below *fd*; read-only directories are made writable."""
    with contextlib.suppress(OSError):
        os.fchmod(fd, 0o700)
    for name in os.listdir(fd):
        try:
            os.unlink(name, dir_fd=fd)
        except IsADirectoryError:
            child = child_dir(fd, name)
            try:
                empty_dir(child)
                os.rmdir(name, dir_fd=fd)
            finally:
                os.close(child)
        except OSError:
            pass


def remove_entry(parent_fd: int, name: str) -> None:
    with contextlib.suppress(OSError):
        os.rmdir(name, dir_fd=parent_fd)
