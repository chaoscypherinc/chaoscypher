# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Cross-platform file locking utilities.

Provides file locking functions that work on both Unix (using fcntl) and
Windows (using msvcrt). This enables safe multi-process synchronization
for database initialization and other operations requiring exclusive access.

Usage:
    from chaoscypher_core.utils.filelock import held_lock

    with held_lock(Path("myfile.lock")):
        ...  # critical section
"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
from typing import IO, TYPE_CHECKING

import structlog


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

logger = structlog.get_logger(__name__)


if sys.platform == "win32":
    import msvcrt

    def lock_file(file: IO, exclusive: bool = True, blocking: bool = True) -> None:
        """Acquire a lock on a file (Windows implementation).

        Uses msvcrt.locking() for Windows file locking. Note that msvcrt locks
        are always exclusive (no shared lock support).

        Args:
            file: Open file object to lock
            exclusive: Whether to acquire exclusive lock (ignored on Windows,
                always exclusive)
            blocking: If True, wait for lock. If False, raise BlockingIOError
                if lock unavailable.

        Raises:
            BlockingIOError: If blocking=False and lock cannot be acquired

        """
        if not blocking:
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                msg = "Could not acquire file lock"
                raise BlockingIOError(msg) from exc
        else:
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)

    def unlock_file(file: IO) -> None:
        """Release a lock on a file (Windows implementation).

        Args:
            file: Open file object to unlock

        """
        # Already unlocked or file closed — safe to ignore.
        with contextlib.suppress(OSError):
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

    @contextlib.contextmanager
    def locked_folder(folder: Path) -> Iterator[None]:
        """Hold a folder for one change to its files (Windows implementation).

        Windows cannot open a folder, so a file in it stands for it.
        """
        with open(folder / ".folder.lock", "a", encoding="utf-8") as handle:
            lock_file(handle)
            try:
                yield
            finally:
                unlock_file(handle)

else:
    import fcntl

    def lock_file(file: IO, exclusive: bool = True, blocking: bool = True) -> None:
        """Acquire a lock on a file (Unix implementation).

        Uses fcntl.flock() for Unix file locking.

        Args:
            file: Open file object to lock
            exclusive: If True, acquire exclusive lock. If False, shared lock.
            blocking: If True, wait for lock. If False, raise BlockingIOError
                if lock unavailable.

        Raises:
            BlockingIOError: If blocking=False and lock cannot be acquired

        """
        flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        if not blocking:
            flags |= fcntl.LOCK_NB
        fcntl.flock(file.fileno(), flags)

    def unlock_file(file: IO) -> None:
        """Release a lock on a file (Unix implementation).

        Args:
            file: Open file object to unlock

        """
        fcntl.flock(file.fileno(), fcntl.LOCK_UN)

    @contextlib.contextmanager
    def locked_folder(folder: Path) -> Iterator[None]:
        """Hold a folder for one change to its files (Unix implementation).

        The lock is on the folder itself: no lock file that a link could stand in for,
        or that another user of the folder could not open.
        """
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
            except OSError as exc:
                # Some network file systems lock only what is open for writing, which
                # a folder never is. The change itself is one rename either way.
                if exc.errno not in {errno.EBADF, errno.ENOLCK, errno.EOPNOTSUPP}:
                    raise
                logger.warning("folder_lock_not_supported", error=str(exc))
            yield
        finally:
            os.close(descriptor)


def _still_at(file: IO, path: Path) -> bool:
    """Whether ``path`` still names the open ``file`` (nobody deleted or replaced it)."""
    try:
        return os.path.samestat(os.fstat(file.fileno()), path.stat())
    except FileNotFoundError:
        return False


@contextlib.contextmanager
def held_lock(path: Path, *, on_wait: Callable[[], None] | None = None) -> Iterator[None]:
    """Hold the exclusive cross-process lock at ``path``, waiting for it if need be.

    The one way to hold a lock file for a block. Two rules keep it a mutex:

    * The lock file is NEVER deleted here. A lock belongs to the open file, not to
      its name: delete the name while another process waits and that process goes
      on to lock the deleted file, while the next one makes a new file and locks
      that. A leftover lock file is harmless.
    * Someone else may delete it (deleting a database deletes its folder), so a
      lock is only kept when ``path`` still names the file it was taken on;
      otherwise it is taken again on the new one.

    Not re-entrant: a second take in one process waits on the first. The folder is
    made when missing. ``on_wait`` runs once, before the first wait.
    """
    waited = False
    while True:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            try:
                lock_file(handle, blocking=False)
            except BlockingIOError:
                if on_wait is not None and not waited:
                    on_wait()
                waited = True
                lock_file(handle, blocking=True)
            try:
                if _still_at(handle, path):
                    yield
                    return
            finally:
                unlock_file(handle)


def database_lock_path(db_path: Path, name: str) -> Path:
    """The lock file ``name`` beside the database file ``db_path`` really is.

    Links are followed, as ``get_engine`` does, so a database has one lock file
    whichever name it is opened by.
    """
    return db_path.resolve().parent / name
