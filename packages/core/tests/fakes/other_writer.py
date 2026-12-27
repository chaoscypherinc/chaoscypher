# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Another process writing at the worst moment of every write, without a second process or a clock.

SQLite waits for another writer only when a transaction has read nothing yet. A write that
reads first fails at once with "database is locked", and what it reads need not be a query of
ours: a cached statement compiled again opens the full-text tables its triggers name. A commit
made *before* the statement is handed to the driver never shows that (tried 2026-12-24 over
35,000 writes): the read begins inside it. So :func:`writes_beside_another_process` does two
things for each write that opens a transaction:

1. another connection changes the schema and this one renews its statistics, so the cached
   write has to be compiled again;
2. from SQLite's trace hook, as ``BEGIN IMMEDIATE`` and then the write itself start (after the
   compiling, before the lock is asked for), the other connection commits, if the lock is free.

A read left open on the connection (a cursor not fetched to its end) fails the same way.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import event


if TYPE_CHECKING:
    from sqlalchemy.engine import Connection, Engine

_WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE")
_BEGIN = "BEGIN IMMEDIATE"
_RENEW_STATISTICS = "PRAGMA optimize=0x10012"


def _starts(sql: str, *words: str) -> bool:
    return sql.lstrip().upper().startswith(words)


class OtherWriter:
    """The other process: one connection of its own, and what it did."""

    def __init__(self, db_path: Path) -> None:
        """Connect; it never waits longer than a moment for the lock."""
        self._connection = sqlite3.connect(
            db_path, timeout=0.02, isolation_level=None, check_same_thread=False
        )
        self.commits_inside = 0

    def commit(self) -> bool:
        """Commit a change of the schema; False when somebody holds the writer lock."""
        try:
            self._connection.execute("CREATE TABLE other_process (x)")
            self._connection.execute("DROP TABLE other_process")
        except sqlite3.OperationalError:
            return False
        return True

    def have_statements_compiled_again(self, connection: sqlite3.Connection) -> None:
        """Make ``connection`` compile its cached statements again at their next use."""
        assert self.commit(), "somebody holds the writer lock"
        connection.execute("SELECT count(*) FROM sqlite_master").fetchall()
        with contextlib.suppress(sqlite3.OperationalError):  # a read is open: the write will say so
            connection.execute(_RENEW_STATISTICS).fetchall()

    def hold_lock(self) -> None:
        """Take the writer lock."""
        self._connection.execute(_BEGIN)

    def let_go(self) -> None:
        """Commit and give the writer lock back (from a timer's thread, too)."""
        self._connection.execute("COMMIT")

    def close(self) -> None:
        """Close the connection."""
        self._connection.close()


@contextlib.contextmanager
def writes_beside_another_process(engine: Engine, db_path: Path) -> Iterator[OtherWriter]:
    """Every write of ``engine`` that opens a transaction meets another process's commit."""
    other = OtherWriter(db_path)

    def before(conn: Connection, _cursor: Any, statement: str, *_: Any) -> None:
        driver = conn.connection.driver_connection
        assert isinstance(driver, sqlite3.Connection)
        if driver.in_transaction or not _starts(statement, *_WRITES, _BEGIN):
            return
        other.have_statements_compiled_again(driver)
        left = [True, True]  # the BEGIN and the write: one commit as each starts

        def started(sql: str) -> None:
            if left and _starts(sql, *_WRITES, _BEGIN):
                left.pop()
                other.commits_inside += other.commit()

        driver.set_trace_callback(started)

    def stop_tracing(conn: Connection) -> None:
        driver = conn.connection.driver_connection
        assert isinstance(driver, sqlite3.Connection)
        driver.set_trace_callback(None)

    def after(conn: Connection, *_: Any) -> None:
        stop_tracing(conn)

    def failed(context: Any) -> None:
        if context.connection is not None:
            stop_tracing(context.connection)

    listeners = (
        ("before_cursor_execute", before),
        ("after_cursor_execute", after),
        ("handle_error", failed),
    )
    for name, listener in listeners:
        event.listen(engine, name, listener, insert=True)  # before the engine's own
    try:
        yield other
    finally:
        for name, listener in listeners:
            event.remove(engine, name, listener)
        other.close()
