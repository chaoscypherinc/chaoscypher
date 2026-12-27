# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Atomic SQLite database backup helper.

Copies a SQLite database file to a ``<db_parent>/backups/<label>-<ts>.db``
path before a destructive operation (migration, manual reset, etc.).
Uses ``sqlite3.Connection.backup()`` so the source DB can be hot — the
online backup API serializes with WAL checkpoints and doesn't require
stopping writers.

``restore_database`` is the way back, for every caller that puts a copy over a
live database (backup restore, upgrade rollback).

``backup_database`` returns a ``BackupResult`` with the destination path and byte counts so
callers can log what happened and can offer a rollback path pointing at
``backup_path``.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.exceptions import OperationError
from chaoscypher_core.utils.disk import DEFAULT_MIN_BYTES, check_disk_space
from chaoscypher_core.utils.filelock import lock_file, unlock_file


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class BackupResult:
    """Outcome of a successful backup_database() call."""

    source_path: Path
    backup_path: Path
    source_bytes: int
    backup_bytes: int
    timestamp: datetime


def backup_database(
    source_path: Path,
    *,
    label: str,
    backup_dir: Path | None = None,
) -> BackupResult:
    """Create a timestamped backup of a SQLite database file.

    Uses ``sqlite3.Connection.backup()`` for an atomic, online copy.
    Callers can back up a live DB (WAL mode) without stopping writers.

    Args:
        source_path: Path to the source ``.db`` file.
        label: Short identifier embedded in the backup filename, e.g.
            ``"pre-alembic-<revision>"``.
        backup_dir: Destination directory. Defaults to
            ``source_path.parent / "backups"``.

    Returns:
        BackupResult with the destination path and byte counts.

    Raises:
        FileNotFoundError: If ``source_path`` does not exist.
        sqlite3.Error: If the online backup API fails.
    """
    source_path = Path(source_path)
    if not source_path.exists():
        msg = f"Cannot back up missing database: {source_path}"
        raise FileNotFoundError(msg)

    target_dir = backup_dir if backup_dir is not None else source_path.parent / "backups"
    target_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now(UTC)
    ts_str = timestamp.strftime("%Y%m%dT%H%M%SZ")
    safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)
    backup_path = target_dir / f"{safe_label}-{ts_str}.db"

    _copy_file(source_path, backup_path)

    source_bytes = source_path.stat().st_size
    backup_bytes = backup_path.stat().st_size

    logger.info(
        "database_backup_created",
        source=str(source_path),
        backup=str(backup_path),
        source_bytes=source_bytes,
        backup_bytes=backup_bytes,
        label=safe_label,
    )

    return BackupResult(
        source_path=source_path,
        backup_path=backup_path,
        source_bytes=source_bytes,
        backup_bytes=backup_bytes,
        timestamp=timestamp,
    )


# Pages copied between two looks at the clock while a restore waits for a lock.
_RESTORE_PAGES_PER_STEP = 1000

# How long a finished restore waits for readers before it leaves the WAL as it is.
_WAL_WAIT_SECONDS = 5.0

_LOCKED = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
_UNREADABLE = (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT)


def is_unreadable_database(exc: sqlite3.Error) -> bool:
    """Whether SQLite refused the file itself (damaged, or not a database at all)."""
    code = getattr(exc, "sqlite_errorcode", None)
    return code is not None and (code & 0xFF) in _UNREADABLE


@contextlib.contextmanager
def database_copies_lock(db_path: Path) -> Iterator[None]:
    """Hold the cross-process lock on ``db_path``'s backups, safety copies and restores.

    One restore at a time, and no backup is deleted or pruned under one. Not
    re-entrant (see :func:`~chaoscypher_core.database.migrations.startup.upgrade_lock`);
    the lock file is left in place for the reason given there. A deleted database has
    no folder and nothing to restore over, so nothing is locked (and no folder made,
    which would bring the database back as an empty one).
    """
    if not db_path.parent.is_dir():
        yield
        return
    lock_path = db_path.with_name(f"{db_path.name}.backup.lock")
    with open(lock_path, "w", encoding="utf-8") as handle:
        lock_file(handle)
        try:
            yield
        finally:
            unlock_file(handle)


def restore_database(
    backup_path: Path,
    db_path: Path,
    *,
    lock_wait_seconds: float | None = None,
    before_write: Callable[[], None] | None = None,
    on_change: Callable[[], None] | None = None,
) -> None:
    """Replace everything in ``db_path`` with ``backup_path``: whole, or not at all.

    The backup is checked first, and the connection it was checked on is the one it is
    copied from: a backup deleted or replaced meanwhile changes nothing.

    The copy goes *through* SQLite (the online backup API) as one transaction, so a
    failure or a kill partway leaves the database as it was, and every other
    connection, this process's or another's, goes on with the restored content.
    Overwriting the file under them, as this used to, let a connection nobody had
    closed write its stale pages into it.

    Only a database SQLite cannot read (damaged, or not a database) is replaced as a
    file: the copy is completed beside it, flushed to disk, and then renamed over it.

    Args:
        backup_path: The copy to restore from. It is only read.
        db_path: The live database. Created when missing.
        lock_wait_seconds: How long to wait for another writer to finish. Defaults to
            the database connection timeout.
        before_write: Called once the backup is found good, before anything changes:
            the place to check the disk and to copy the current state aside.
        on_change: Called once the content is replaced, or just before the file is
            (an unreadable database). An error without it changed nothing.

    Raises:
        OperationError: If the backup is missing, damaged or has no tables, or another
            writer held the database for the whole wait.
        sqlite3.Error: If the copy fails, for example on a full disk.
    """
    if lock_wait_seconds is None:
        from chaoscypher_core.settings import database_settings_in_use

        lock_wait_seconds = float(database_settings_in_use().connection_timeout_secs)

    db_path.parent.mkdir(parents=True, exist_ok=True)
    with (
        database_copies_lock(db_path),
        contextlib.closing(_open_good_backup(backup_path)) as source,
    ):
        if before_write is not None:
            before_write()
        _dispose_engines()
        try:
            _copy_into_live(source, db_path, lock_wait_seconds)
            if on_change is not None:
                on_change()
        except sqlite3.DatabaseError as exc:
            # The source was just checked, so this is about the live file.
            if not is_unreadable_database(exc):
                raise
            logger.warning("database_restore_replaces_file", path=str(db_path), error=str(exc))
            if on_change is not None:
                on_change()
            _replace_file(source, db_path)
        # Again: a connection opened meanwhile may have read the old content into its session.
        _dispose_engines()
        _shrink_wal(db_path)


def _open_good_backup(backup_path: Path) -> sqlite3.Connection:
    """Open a backup to restore from, once it is known to be whole and to hold tables.

    Read-only: a plain ``connect`` would create a missing file, and an empty file is a
    valid database whose restore would wipe the live one.
    """
    try:
        source = connect_read_only(backup_path)
    except sqlite3.OperationalError as exc:
        msg = f"Invalid backup file: {exc}"
        raise OperationError(msg, operation="backup_restore") from exc
    try:
        verdict = (
            source.execute("PRAGMA quick_check(1)").fetchone()[0]
            if count_tables(source)
            else "it has no tables"
        )
    except sqlite3.DatabaseError as exc:
        source.close()
        msg = f"Invalid backup file: {exc}"
        raise OperationError(msg, operation="backup_restore") from exc
    except BaseException:
        source.close()
        raise
    if verdict != "ok":
        source.close()
        msg = f"Invalid backup file: {verdict}"
        raise OperationError(msg, operation="backup_restore")
    return source


def connect_read_only(path: Path) -> sqlite3.Connection:
    """Open a database that must exist; the connection never changes or creates it."""
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def count_tables(conn: sqlite3.Connection) -> int:
    """How many tables a database has, SQLite's own not counted."""
    sql = (
        "SELECT count(*) FROM sqlite_master WHERE type='table' AND substr(name, 1, 7) <> 'sqlite_'"
    )
    return int(conn.execute(sql).fetchone()[0])


def _copy_into_live(source: sqlite3.Connection, db_path: Path, lock_wait_seconds: float) -> None:
    """Copy ``source`` over the content of ``db_path`` in one transaction."""
    deadline = time.monotonic() + lock_wait_seconds

    def _give_up_when_locked_out(status: int, _remaining: int, _total: int) -> None:
        if (status & 0xFF) in _LOCKED and time.monotonic() >= deadline:
            msg = (
                "The database is busy: something has been writing to it all along. "
                "Nothing was changed; try again when it is idle."
            )
            raise OperationError(msg, operation="backup_restore")

    with (
        contextlib.closing(sqlite3.connect(str(db_path), timeout=lock_wait_seconds)) as live,
        _in_page_size_of(live, source, db_path) as fitting,
    ):
        fitting.backup(live, pages=_RESTORE_PAGES_PER_STEP, progress=_give_up_when_locked_out)


@contextlib.contextmanager
def _in_page_size_of(
    live: sqlite3.Connection, source: sqlite3.Connection, db_path: Path
) -> Iterator[sqlite3.Connection]:
    """``source``, or a converted copy of it when ``live`` has another page size.

    A WAL database cannot change its page size, so it only takes a copy that has the
    same one. The converted copy is a working file beside the database.
    """
    # Reads the file, so an unreadable one is found out here, before anything is written.
    pages = live.execute("PRAGMA page_count").fetchone()[0]
    live.execute("SELECT count(*) FROM sqlite_master").fetchone()
    wanted, given = (int(conn.execute("PRAGMA page_size").fetchone()[0]) for conn in (live, source))
    if not pages or wanted == given:
        yield source
        return
    check_disk_space(
        db_path.parent,
        min_bytes=given * source.execute("PRAGMA page_count").fetchone()[0] + DEFAULT_MIN_BYTES,
    )
    converted = db_path.with_name(f"{db_path.name}.converting")
    converted.unlink(missing_ok=True)
    try:
        source.execute(f"PRAGMA page_size={wanted}")
        vacuum_into(source, converted)
        with contextlib.closing(sqlite3.connect(str(converted))) as conn:
            yield conn
    finally:
        converted.unlink(missing_ok=True)


def vacuum_into(conn: sqlite3.Connection, target: Path) -> None:
    """Write a clean copy of ``conn``'s database to ``target``, which must not exist."""
    # VACUUM INTO takes no parameters; quotes in the path are doubled.
    quoted = str(target).replace("'", "''")
    conn.execute(f"VACUUM INTO '{quoted}'")


def _shrink_wal(db_path: Path) -> None:
    """Fold the restored content back into the file; best effort.

    The whole copy went through the WAL, which is as large as the database until it is
    truncated. A reader still open on the old content is waited for a moment; if it
    outlasts that, the WAL is cut to the engine's ``journal_size_limit`` by a later write.
    """
    try:
        with contextlib.closing(sqlite3.connect(str(db_path), timeout=_WAL_WAIT_SECONDS)) as live:
            busy = live.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    except sqlite3.Error:
        busy = 1
    if busy:
        logger.info("restore_wal_left_for_later", path=str(db_path))


def _replace_file(source: sqlite3.Connection, db_path: Path) -> None:
    """Put a copy of ``source`` in the place of ``db_path``, sidecars removed."""
    staged = db_path.with_name(f"{db_path.name}.restoring")
    staged.unlink(missing_ok=True)
    try:
        with contextlib.closing(sqlite3.connect(str(staged))) as target:
            source.backup(target)
        _flush_to_disk(staged)
        # The old file's WAL would replay onto the new one.
        for suffix in ("-wal", "-shm"):
            db_path.with_name(f"{db_path.name}{suffix}").unlink(missing_ok=True)
        staged.replace(db_path)
        _flush_to_disk(db_path.parent)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def _flush_to_disk(path: Path) -> None:
    """``fsync`` a file or a folder, so a rename after (or of) it survives a power cut."""
    if path.is_dir() and sys.platform == "win32":
        return  # a folder cannot be opened there
    descriptor = os.open(path, os.O_RDONLY if path.is_dir() else os.O_RDWR)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _copy_file(source_path: Path, target_path: Path) -> None:
    """Copy ``source_path`` to ``target_path`` with the online backup API, its WAL included."""
    with (
        contextlib.closing(sqlite3.connect(str(source_path))) as source,
        contextlib.closing(sqlite3.connect(str(target_path))) as target,
    ):
        source.backup(target)


def _dispose_engines() -> None:
    """Close this process's idle pooled connections; a failure never stops a restore."""
    try:
        from chaoscypher_core.adapters.sqlite.engine import dispose_all_engines

        dispose_all_engines()
    except Exception:
        logger.warning("engine_invalidation_skipped", exc_info=True)


def _backup_sort_key(path: Path) -> tuple[int, float]:
    """Sort key ranking backups by their embedded ISO-8601-UTC timestamp.

    Backup filenames are ``<label>-<YYYYmmddTHHMMSSZ>.db``. The timestamp is
    the token after the final ``-`` (the timestamp itself contains no ``-``),
    so ``rsplit`` isolates it even when the label contains hyphens
    (e.g. ``pre-0005``). Well-formed timestamps rank above non-conforming
    names, which fall back to filesystem mtime so a stray ``.db`` file never
    crashes the sort.
    """
    ts_token = path.stem.rsplit("-", 1)[-1]
    try:
        parsed = datetime.strptime(ts_token, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return (0, path.stat().st_mtime)
    return (1, parsed.timestamp())


def latest_backup(
    source_path: Path,
    *,
    backup_dir: Path | None = None,
) -> Path | None:
    """Return the most recent backup for ``source_path``, or None.

    Resolves the same ``<db_parent>/backups/`` directory that
    ``backup_database()`` writes to and returns the newest ``*.db`` file,
    ranked by the ISO-8601-UTC timestamp (``YYYYmmddTHHMMSSZ``) embedded at
    the end of each filename. Ranking by the whole filename would be wrong:
    the name is ``<label>-<timestamp>.db`` and the varying label prefix
    dominates a lexical sort, so a lexically-largest name is not necessarily
    the chronologically-latest backup (e.g. a ``pre-...`` backup sorts after a
    ``manual-...`` one regardless of time). Files whose name does not carry a
    parseable timestamp fall back to their modification time.

    Args:
        source_path: The original database path whose backups we want.
        backup_dir: Override for the backup directory.

    Returns:
        Path to the latest backup file, or None if the directory has
        no backups yet (or doesn't exist).
    """
    target_dir = backup_dir if backup_dir is not None else Path(source_path).parent / "backups"
    if not target_dir.is_dir():
        return None
    candidates = sorted(target_dir.glob("*.db"), key=_backup_sort_key)
    return candidates[-1] if candidates else None


def free_space_ok(
    source_path: Path,
    *,
    headroom: float = 1.2,
    backup_dir: Path | None = None,
) -> bool:
    """True if the backup target has room for a full copy of ``source_path``.

    Requires free bytes >= source size * ``headroom`` (default 20% slack).
    Probes the backups dir's filesystem, walking up to the nearest existing
    parent if the backups dir doesn't exist yet.

    Args:
        source_path: Live SQLite database that would be copied.
        headroom: Multiplier on source size for required free space.
        backup_dir: Override target dir (default ``<db_parent>/backups``).

    Returns:
        True if there is enough free space, else False.
    """
    source_path = Path(source_path)
    target = backup_dir if backup_dir is not None else source_path.parent / "backups"
    probe = target
    while not probe.exists():
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError:
        logger.warning("free_space_probe_failed", path=str(probe))
        return True  # don't block on an unmeasurable filesystem
    needed = int(source_path.stat().st_size * headroom)
    ok = free >= needed
    if not ok:
        logger.warning("insufficient_backup_space", free=free, needed=needed, path=str(probe))
    return ok


__all__ = [
    "BackupResult",
    "backup_database",
    "connect_read_only",
    "count_tables",
    "database_copies_lock",
    "free_space_ok",
    "is_unreadable_database",
    "latest_backup",
    "restore_database",
    "vacuum_into",
]
