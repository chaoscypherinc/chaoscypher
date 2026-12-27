# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A copied new database is the database the migrations build, and only a new one is copied."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.database.engine import prepare_database
from chaoscypher_core.database.migrations import runner
from chaoscypher_core.testing.database_copy import (  # noqa: F401 — the fixtures under test
    migrated_database,
    new_databases_copied,
)


# The clock writes these, once per database.
_WRITTEN_AT = {"created_at", "updated_at", "started_at", "finished_at", "last_run_at"}


def _contents(db_path: Path) -> dict[str, Any]:
    """The schema as written and every plain table's rows, without the times they were written."""
    with closing(sqlite3.connect(db_path)) as con:
        schema = con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY 1, 2").fetchall()
        contents: dict[str, Any] = {"schema": schema}
        for kind, name, sql in schema:
            if kind != "table" or "VIRTUAL" in (sql or "").upper():
                continue
            cursor = con.execute(f'SELECT * FROM "{name}"')
            keep = [i for i, c in enumerate(cursor.description) if c[0] not in _WRITTEN_AT]
            contents[name] = sorted(repr([row[i] for i in keep]) for row in cursor)
    return contents


@pytest.fixture
def migrations_run(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The revisions the migrations were really run to."""
    ran: list[str] = []
    real = runner.command.upgrade

    def upgrade(config: Any, revision: str) -> None:
        ran.append(revision)
        real(config, revision)

    monkeypatch.setattr(runner.command, "upgrade", upgrade)
    return ran


def test_a_copy_is_what_the_migrations_build(
    tmp_path: Path,
    migrated_database: Path,  # noqa: F811 — the fixture
    migrations_run: list[str],
) -> None:
    migrated_database.unlink(missing_ok=True)
    built, copied = tmp_path / "built.db", tmp_path / "copied.db"
    assert prepare_database(built, "notes")
    assert migrations_run == ["head"]
    assert prepare_database(copied, "notes")
    assert migrations_run == ["head"]
    assert runner.current_revision(copied) == runner.head_revision()
    assert _contents(copied) == _contents(built)


def test_a_database_with_something_in_it_is_upgraded_not_replaced(
    tmp_path: Path, migrations_run: list[str]
) -> None:
    assert prepare_database(tmp_path / "first.db", "notes")
    migrations_run.clear()

    old = tmp_path / "old.db"
    runner.upgrade_to(old, "head-1")
    with get_engine(old).begin() as con:
        con.exec_driver_sql("CREATE TABLE mine (word TEXT)")
        con.exec_driver_sql("INSERT INTO mine VALUES ('kept')")
    runner.upgrade_to_head(old)
    assert migrations_run == ["head-1", "head"]
    with get_engine(old).connect() as con:
        assert con.exec_driver_sql("SELECT word FROM mine").scalar() == "kept"
