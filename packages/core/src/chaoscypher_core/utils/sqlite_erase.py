# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Take deleted rows out of a SQLite database's write-ahead log.

A deleted row's old page stays readable in the ``-wal`` file until the log is reset and
overwritten, even with ``PRAGMA secure_delete`` (which zeroes the row in the database file
itself). :func:`truncate_wal` moves the log into the database and empties the file.
"""

from __future__ import annotations

import sqlite3


TRUNCATE_WAIT_MS = 2000
"""How long :func:`truncate_wal` waits for other connections: a checkpoint is best-effort,
so it never waits as long as a write does."""


def truncate_wal(con: sqlite3.Connection, wait_ms: int | None = None) -> bool:
    """Checkpoint ``con``'s write-ahead log and empty its file; False when another connection held it.

    ``con`` must be in no transaction. It waits ``wait_ms`` (:data:`TRUNCATE_WAIT_MS` when
    None) for the others; its busy timeout is restored afterwards.
    """
    before = int(con.execute("PRAGMA busy_timeout").fetchone()[0])
    con.execute(f"PRAGMA busy_timeout={TRUNCATE_WAIT_MS if wait_ms is None else wait_ms}")
    try:
        busy = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    except sqlite3.OperationalError:  # locked past the wait
        return False
    finally:
        con.execute(f"PRAGMA busy_timeout={before}")
    return int(busy) == 0


__all__ = ["TRUNCATE_WAIT_MS", "truncate_wal"]
