# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A new test database is a copy of one the migrations built, not a build of its own.

Test infrastructure only. Building a database runs every migration, which was most of the time of
the tests that open one each (the memory tools, the site tools). With
:func:`new_databases_copied` the first new database of the process is built as in the app, by the
migrations, and each later one is that database's pages, copied. Everything else of opening a
database (the state check, the shipped templates) runs as always.

A test about building or upgrading a database must not ask for it: ``conftest.py`` files of
folders whose tests only need a database import it.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest

from chaoscypher_core.database.migrations import runner


if TYPE_CHECKING:
    from pathlib import Path


def _copy(source: Path, target: Path) -> None:
    """Every page of ``source`` into ``target``, which other connections may have open."""
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(target)) as new:
        old.backup(new)


def copy_new_databases(monkeypatch: pytest.MonkeyPatch, migrated: Path) -> None:
    """Until ``monkeypatch`` is undone, building a new database to head copies ``migrated``.

    The first build writes ``migrated``. Only a database with nothing in it, and only to head:
    any other upgrade runs its migrations.
    """
    real = runner.upgrade_to

    def upgrade_to(db_path: Path, revision: str) -> None:
        if revision != "head" or runner.schema_start(db_path) is not runner.SchemaStart.NEW:
            real(db_path, revision)
        elif migrated.exists():
            _copy(migrated, db_path)
        else:
            real(db_path, revision)
            _copy(db_path, migrated)

    monkeypatch.setattr(runner, "upgrade_to", upgrade_to)


@pytest.fixture(scope="session")
def migrated_database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Where this process keeps its built database; the file is there after the first build."""
    return tmp_path_factory.mktemp("migrated") / "app.db"


@pytest.fixture(autouse=True)
def new_databases_copied(migrated_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test's new databases are copies (:func:`copy_new_databases`)."""
    copy_new_databases(monkeypatch, migrated_database)
