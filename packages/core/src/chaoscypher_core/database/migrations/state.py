# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Upgrade state table.

Sibling of Alembic's ``alembic_version``. Tracks whether the worker
should boot or stay in maintenance mode. Single-row table on purpose —
the state is global to the database, not per-migration.

Consumed by:

- The tier-aware startup runner (writes ``ready=False`` + blocked_on
  when a pending MANUAL migration is gated, the backup cannot be taken,
  or an apply fails).
- The Cortex upgrade-gate middleware (returns 503 on /api/* unless ready).
- The Neuron worker's upgrade gate (sleep-loops while ready=False).
- The Cortex ``/upgrade`` API and Interface maintenance page.
- The CLI ``chaoscypher db migrate`` subcommand.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import text

from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.database.backup import connect_read_only


if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Connection


logger = structlog.get_logger(__name__)


_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS chaoscypher_upgrade_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    ready INTEGER NOT NULL DEFAULT 1,
    blocked_on TEXT NOT NULL DEFAULT '[]',
    last_backup TEXT,
    message TEXT NOT NULL DEFAULT '',
    last_applied TEXT NOT NULL DEFAULT '[]',
    data_changing INTEGER NOT NULL DEFAULT 0,
    put_back INTEGER NOT NULL DEFAULT 0
)
"""


PUT_BACK_MESSAGE = (
    "The database was put back to a backup from before an upgrade, so it was not "
    "upgraded again. To stay on the older version, install that version and start it. "
    "To go on with this version, apply the upgrade; a backup is taken first."
)
"""What a database blocked by a restore says (see ``UpgradeState.put_back``)."""


@dataclass(frozen=True)
class UpgradeState:
    """Typed projection of the chaoscypher_upgrade_state row.

    ``put_back``: a person restored a backup from before the pending migrations (an
    upgrade rollback, or an old backup). No start applies them; the block ends when
    the older version runs again, or when a person chooses to upgrade.
    """

    ready: bool
    blocked_on: list[str] = field(default_factory=list)
    last_backup: str | None = None
    message: str = ""
    last_applied: list[str] = field(default_factory=list)
    data_changing: bool = False
    put_back: bool = False


_RECORD_DEFAULTS = {
    "ready": 1,
    "blocked_on": "[]",
    "last_backup": None,
    "message": "",
    "last_applied": "[]",
    "data_changing": 0,
    "put_back": 0,
}


def read_record(db_path: Path) -> dict[str, object] | None:
    """The database's revision and upgrade record as stored, without changing the file.

    Read before and after a restore, it tells whether the restore happened. A missing
    database, table or column reads as its default, so making the table is no change.
    None when the database cannot be read.
    """
    revision = None
    record: dict[str, object] = dict(_RECORD_DEFAULTS)
    if db_path.exists():
        try:
            with contextlib.closing(connect_read_only(db_path)) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
                if "alembic_version" in tables:
                    row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
                    revision = row[0] if row else None
                if "chaoscypher_upgrade_state" in tables:
                    cursor = conn.execute("SELECT * FROM chaoscypher_upgrade_state WHERE id = 1")
                    names = [column[0] for column in cursor.description]
                    record |= dict(zip(names, cursor.fetchone() or (), strict=False))
        except sqlite3.Error:
            return None
    return {"revision": revision, **{name: record[name] for name in _RECORD_DEFAULTS}}


def _ensure_columns(conn: Connection) -> None:
    """Add new columns to a pre-existing upgrade-state table (idempotent)."""
    existing = {
        row[1]
        for row in conn.exec_driver_sql("PRAGMA table_info(chaoscypher_upgrade_state)").fetchall()
    }
    if "last_applied" not in existing:
        conn.exec_driver_sql(
            "ALTER TABLE chaoscypher_upgrade_state "
            "ADD COLUMN last_applied TEXT NOT NULL DEFAULT '[]'"
        )
    if "data_changing" not in existing:
        conn.exec_driver_sql(
            "ALTER TABLE chaoscypher_upgrade_state "
            "ADD COLUMN data_changing INTEGER NOT NULL DEFAULT 0"
        )
    if "put_back" not in existing:
        conn.exec_driver_sql(
            "ALTER TABLE chaoscypher_upgrade_state ADD COLUMN put_back INTEGER NOT NULL DEFAULT 0"
        )


def _ensure_table(db_path: Path) -> None:
    engine = get_engine(db_path)
    with engine.begin() as conn:
        conn.exec_driver_sql(_TABLE_DDL)
        conn.exec_driver_sql(
            "INSERT OR IGNORE INTO chaoscypher_upgrade_state (id, ready) VALUES (1, 1)"
        )
        _ensure_columns(conn)


def get_upgrade_state(db_path: Path) -> UpgradeState:
    """Read the current upgrade state row."""
    _ensure_table(db_path)
    engine = get_engine(db_path)
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT ready, blocked_on, last_backup, message, "
                "       last_applied, data_changing, put_back "
                "FROM chaoscypher_upgrade_state WHERE id = 1"
            )
        ).fetchone()
    if row is None:
        return UpgradeState(ready=True)
    return UpgradeState(
        ready=bool(row[0]),
        blocked_on=json.loads(row[1] or "[]"),
        last_backup=row[2],
        message=row[3] or "",
        last_applied=json.loads(row[4] or "[]"),
        data_changing=bool(row[5]),
        # An older version clears a block without knowing this column.
        put_back=bool(row[6]) and not row[0],
    )


def set_upgrade_state(
    db_path: Path,
    *,
    ready: bool,
    blocked_on: list[str],
    last_backup: str | None,
    message: str,
    last_applied: list[str] | None = None,
    data_changing: bool = False,
    put_back: bool = False,
) -> None:
    """Upsert the upgrade-state row."""
    _ensure_table(db_path)
    engine = get_engine(db_path)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE chaoscypher_upgrade_state "
                "SET ready = :ready, blocked_on = :blocked_on, "
                "    last_backup = :last_backup, message = :message, "
                "    last_applied = :last_applied, data_changing = :data_changing, "
                "    put_back = :put_back "
                "WHERE id = 1"
            ),
            {
                "ready": 1 if ready else 0,
                "blocked_on": json.dumps(blocked_on),
                "last_backup": last_backup,
                "message": message,
                "last_applied": json.dumps(last_applied or []),
                "data_changing": 1 if data_changing else 0,
                "put_back": 1 if put_back else 0,
            },
        )
    logger.info(
        "upgrade_state_updated",
        ready=ready,
        blocked_on=blocked_on,
        last_backup=last_backup,
        data_changing=data_changing,
        put_back=put_back,
    )


# Substrings that mark a SQLite apply failure caused by the live schema
# being AHEAD of its recorded stamp — a migration re-creates an object that
# already exists. The usual cause is an upgrade interrupted partway (the
# DDL ran but the stamp was never written), or a legacy DB built by the
# retired reflective auto-migrator.
SCHEMA_AHEAD_OF_STAMP_SIGNATURES: tuple[str, ...] = (
    "duplicate column",
    "already exists",
    "no such column",
)


def describe_apply_failure(exc: Exception, *, last_backup: str | None) -> str:
    """Turn a migration apply exception into an honest, actionable message.

    Plain-language summary first (so the gist is skimmable), then the
    underlying error and the safe next step. Detects the "schema ahead of
    its recorded version" signature so the message names the real cause
    instead of a generic failure. Shared by the startup runner and the MCP
    apply handler so every surface speaks with one voice.
    """
    err = " ".join(str(exc).split())
    is_drift = any(sig in err.lower() for sig in SCHEMA_AHEAD_OF_STAMP_SIGNATURES)

    if last_backup:
        recovery = (
            "Your data is safe — a pre-upgrade backup was saved. Roll back from the "
            "upgrade page (or run `chaoscypher db migrate rollback`), then retry."
        )
    else:
        recovery = (
            "Check the server logs (stderr) and roll back from a backup, if one "
            "exists, before retrying."
        )

    if is_drift:
        return (
            "The database could not finish upgrading because a migration tried to "
            "create schema that already exists. The database's recorded version is "
            "behind its actual schema — usually the result of an upgrade that was "
            f"interrupted partway. {recovery} If it recurs, the database may need to "
            f"be re-created. (Underlying error: {err})"
        )
    return f"The database upgrade failed before completing. {recovery} (Underlying error: {err})"


def clear_upgrade_state(db_path: Path) -> None:
    """Mark the DB ready, clear blocked_on and message."""
    set_upgrade_state(db_path, ready=True, blocked_on=[], last_backup=None, message="")


def record_successful_upgrade(
    db_path: Path,
    *,
    applied: list[str],
    last_backup: str | None,
    data_changing: bool,
) -> None:
    """Mark ready after a successful auto-apply, retaining rollback info.

    Unlike :func:`clear_upgrade_state`, this keeps ``last_backup`` and the
    applied revision list so a silently-applied (data-changing) upgrade can
    still be rolled back and surfaced to the operator afterwards.
    """
    set_upgrade_state(
        db_path,
        ready=True,
        blocked_on=[],
        last_backup=last_backup,
        message="",
        last_applied=applied,
        data_changing=data_changing,
    )


__all__ = [
    "PUT_BACK_MESSAGE",
    "SCHEMA_AHEAD_OF_STAMP_SIGNATURES",
    "UpgradeState",
    "clear_upgrade_state",
    "describe_apply_failure",
    "get_upgrade_state",
    "read_record",
    "record_successful_upgrade",
    "set_upgrade_state",
]
