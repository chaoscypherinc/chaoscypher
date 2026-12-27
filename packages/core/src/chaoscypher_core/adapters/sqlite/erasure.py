# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""What a database file still owes after private text was deleted from it.

Kept in ``search_metadata``, beside the full-text indexes most of it concerns:

- **owed**: a memory was deleted and its words were not yet cleared from the full-text
  indexes and the write-ahead log. Set in the delete's own transaction (:func:`owe`), so a
  process that dies right after the commit leaves the debt, and paid by
  ``SearchRepository.erase_deleted_text``, at the latest when the database is next opened.
- **last delete**: a token that changes with every such delete, so work that read the
  graph before one never writes the deleted names back (the stored graph snapshot).
- **free space erased**: ``PRAGMA secure_delete`` zeroes what is deleted from now on, but a
  build before it left copies of old rows in the file's free space. One ``VACUUM`` rewrites
  the file without them (:func:`erase_free_space`).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

import structlog

from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.models import MEMORY_SOURCE_TYPE
from chaoscypher_core.utils.id import generate_hex_id
from chaoscypher_core.utils.sqlite_erase import truncate_wal


if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

logger = structlog.get_logger(__name__)

ErasePart = Literal["index", "log", "free_space", "old_pages"]
"""A place deleted text can still be in: the full-text indexes, the log, the free space, or the
old pages of a file already rewritten, which go once no other program reads the database."""

SEARCH_METADATA_DDL = (
    "CREATE TABLE IF NOT EXISTS search_metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL)"
)
_OWED = "erase_owed"
_LAST_DELETE = "last_memory_delete"
_FREE_SPACE_ERASED = "free_space_erased"
_REWRITTEN = "rewritten"
"""The file is rewritten, and its old pages go once the log can be emptied: never rewrite again."""
_ERASED = "erased"

AUTO_COMPACT_MAX_BYTES = 512 * 1024 * 1024
"""The largest file compacted while it is being opened (seconds); a larger one waits for
``chaoscypher db compact``."""
_COMPACT_WAIT_MS = 2000
_RETRY_WAIT_MS = 100
_ROOM = 1.2
"""Free space a compaction needs, per copy, as a multiple of the file."""


class Compaction(Enum):
    """How :func:`erase_free_space` ended."""

    DONE = "done"
    TOO_LARGE = "too_large"
    NO_ROOM = "no_room"
    BUSY = "busy"
    READ_ELSEWHERE = "read_elsewhere"
    """Rewritten, but another program's read keeps the old pages: only the log is left to empty."""


_pending_logged: set[Path] = set()
"""Databases whose pending compaction this process has logged: each open would repeat it."""


def _get(conn: Connection, key: str) -> str | None:
    """Read one record; ``None`` too when the database has no metadata table yet."""
    known = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'search_metadata'"
    if conn.exec_driver_sql(known).fetchone() is None:
        return None
    row = conn.exec_driver_sql("SELECT value FROM search_metadata WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row[0])


def _set(conn: Connection, key: str, value: str) -> None:
    """Write one record in the caller's transaction, making the table if needed."""
    conn.exec_driver_sql(SEARCH_METADATA_DDL)
    conn.exec_driver_sql(
        "INSERT OR REPLACE INTO search_metadata (key, value) VALUES (?, ?)", (key, value)
    )


def owe(conn: Connection) -> None:
    """Record, in the delete's transaction, that deleted text is still to be cleared."""
    token = generate_hex_id()
    _set(conn, _OWED, token)
    _set(conn, _LAST_DELETE, token)


def owed(conn: Connection) -> str | None:
    """The open debt's token, or None."""
    return _get(conn, _OWED)


def last_delete(conn: Connection) -> str | None:
    """The token of the newest memory delete, or None."""
    return _get(conn, _LAST_DELETE)


def settle(conn: Connection, token: str | None) -> None:
    """Close the debt ``token`` named; one a later delete recorded stays."""
    conn.exec_driver_sql("DELETE FROM search_metadata WHERE key = ? AND value = ?", (_OWED, token))


def free_space_erased(conn: Connection) -> bool:
    """Whether the file was compacted since ``secure_delete`` came on (or never needed it)."""
    return _get(conn, _FREE_SPACE_ERASED) == _ERASED


def old_text_left(conn: Connection) -> ErasePart | None:
    """Where text an older build deleted can still be; None when the file holds none."""
    state = _get(conn, _FREE_SPACE_ERASED)
    if state == _ERASED:
        return None
    return "old_pages" if state == _REWRITTEN else "free_space"


def log_emptied(conn: Connection) -> None:
    """The log was emptied: a file already rewritten holds no old page any more."""
    if _get(conn, _FREE_SPACE_ERASED) == _REWRITTEN:
        _set(conn, _FREE_SPACE_ERASED, _ERASED)


def truncate_log(engine: Engine, wait_ms: int | None = None) -> bool:
    """Empty the database's write-ahead log; False when another connection held it."""
    raw = engine.raw_connection()
    try:
        return truncate_wal(cast("sqlite3.Connection", raw.driver_connection), wait_ms)
    finally:
        raw.close()


def writable(engine: Engine, wait_ms: int) -> bool:
    """Whether the database's write lock is free within ``wait_ms``."""
    raw = engine.raw_connection()
    con = cast("sqlite3.Connection", raw.driver_connection)
    before = int(con.execute("PRAGMA busy_timeout").fetchone()[0])
    try:
        con.execute(f"PRAGMA busy_timeout={wait_ms}")
        con.execute("BEGIN IMMEDIATE")
        con.execute("ROLLBACK")
    except sqlite3.OperationalError:
        return False
    finally:
        con.execute(f"PRAGMA busy_timeout={before}")
        raw.close()
    return True


def _may_hold_old_text(conn: Connection) -> bool:
    """Whether the database has a memory, the record of a forgotten one, or free pages.

    Free pages are all that shows of memories an older build deleted as plain sources.
    """
    return bool(
        conn.exec_driver_sql("PRAGMA freelist_count").scalar()
        or conn.exec_driver_sql(
            "SELECT EXISTS (SELECT 1 FROM sources WHERE source_type = ?) "
            "OR EXISTS (SELECT 1 FROM memory_audit)",
            (MEMORY_SOURCE_TYPE,),
        ).scalar()
    )


def _temp_dir() -> Path:
    """Where SQLite writes a ``VACUUM``'s copy (its own search order)."""
    named = (os.environ.get("SQLITE_TMPDIR"), os.environ.get("TMPDIR"))
    places = [Path(p) for p in (*named, "/var/tmp", "/usr/tmp", "/tmp") if p]
    return next((p for p in places if p.is_dir()), Path.cwd())


def _has_room(db_path: Path, size: int) -> bool:
    """Whether the disk takes the two copies a ``VACUUM`` writes: a temporary file, then the log."""
    need = int(size * _ROOM)
    temp = _temp_dir()
    if temp.stat().st_dev == db_path.stat().st_dev:
        return shutil.disk_usage(db_path.parent).free >= 2 * need
    return min(shutil.disk_usage(p).free for p in (temp, db_path.parent)) >= need


def erase_free_space(db_path: Path, *, max_bytes: int | None = None) -> Compaction:
    """Rewrite the database file without its free space, and record that it was done.

    Interrupted at any point, the file is whole and the step runs again. ``VACUUM`` writes
    the new file to the log, so the old pages go only when the log is emptied. While another
    connection's read prevents that it is ``READ_ELSEWHERE``, and the next call only empties the log.
    Writers wait while it runs; it gives up soon on one already writing.

    Args:
        db_path: The database file.
        max_bytes: Leave a larger file alone.

    Raises:
        sqlite3.OperationalError: SQLite could not rewrite the file (a full disk).
    """
    engine = get_engine(db_path)
    with engine.connect() as conn:
        rewritten = _get(conn, _FREE_SPACE_ERASED) == _REWRITTEN
    if not rewritten:
        result = _rewrite(engine, db_path, max_bytes)
        if result is not Compaction.DONE:
            return result
    # a reader that blocked it once may stay for long: do not make every open wait for it
    if not truncate_log(engine, _RETRY_WAIT_MS if rewritten else None):
        return Compaction.READ_ELSEWHERE
    with engine.begin() as conn:
        _set(conn, _FREE_SPACE_ERASED, _ERASED)
    logger.info(
        "database_compaction_done", db_path=str(db_path), size_mb=db_path.stat().st_size >> 20
    )
    return Compaction.DONE


def _rewrite(engine: Engine, db_path: Path, max_bytes: int | None) -> Compaction:
    """``VACUUM`` the file and rebuild the index whose rows that renumbers, then record it."""
    size = db_path.stat().st_size
    if max_bytes is not None and size > max_bytes:
        return Compaction.TOO_LARGE
    if not _has_room(db_path, size):
        return Compaction.NO_ROOM
    logger.info("database_compaction_started", db_path=str(db_path), size_mb=size >> 20)
    raw = engine.raw_connection()
    con = cast("sqlite3.Connection", raw.driver_connection)
    before = int(con.execute("PRAGMA busy_timeout").fetchone()[0])
    try:
        con.execute(f"PRAGMA busy_timeout={_COMPACT_WAIT_MS}")
        con.execute("VACUUM")
        indexed = con.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'fulltext_index'"
        ).fetchone()
        if indexed:  # its content table has no INTEGER key: VACUUM may renumber the rows
            con.execute("INSERT INTO fulltext_index(fulltext_index) VALUES ('rebuild')")
        con.commit()
    except sqlite3.OperationalError as error:
        con.rollback()
        # the low byte is the primary code; SQLITE_BUSY_SNAPSHOT and the like are above it
        if error.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return Compaction.BUSY
        truncate_wal(con, _COMPACT_WAIT_MS)  # give back what the half-written copy took
        raise
    finally:
        con.execute(f"PRAGMA busy_timeout={before}")
        raw.close()
    with engine.begin() as conn:
        _set(conn, _FREE_SPACE_ERASED, _REWRITTEN)
    return Compaction.DONE


def erase_free_space_once(db_path: Path) -> None:
    """The upgrade step, on open: compact a database an older build may have left text in, once.

    One with no memory and no free pages is only recorded. Never blocks an open for long: a large
    file, a full disk or a busy database is left for later, logged once per process, and ``forget`` says so.
    """
    try:
        with get_engine(db_path).begin() as conn:
            if free_space_erased(conn):
                return
            if not _may_hold_old_text(conn):
                _set(conn, _FREE_SPACE_ERASED, _ERASED)
                return
        result = erase_free_space(db_path, max_bytes=AUTO_COMPACT_MAX_BYTES)
    except Exception as error:  # the database opens without it
        logger.warning("database_compaction_failed", db_path=str(db_path), error=str(error))
        return
    if result is not Compaction.DONE and db_path not in _pending_logged:
        _pending_logged.add(db_path)
        logger.warning(
            "database_compaction_pending",
            db_path=str(db_path),
            reason=result.value,
            action=(
                "close the other program that is using the database; the next start finishes"
                if result is Compaction.READ_ELSEWHERE
                else "run `chaoscypher db compact` to erase what older versions left in the file"
            ),
        )


__all__ = [
    "AUTO_COMPACT_MAX_BYTES",
    "SEARCH_METADATA_DDL",
    "Compaction",
    "ErasePart",
    "erase_free_space",
    "erase_free_space_once",
    "free_space_erased",
    "last_delete",
    "log_emptied",
    "old_text_left",
    "owe",
    "owed",
    "settle",
    "truncate_log",
    "writable",
]
