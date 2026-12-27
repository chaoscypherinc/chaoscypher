# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Another process replaces the database file while this one goes on using it.

Two restores over an unreadable file and one rebuild of the folder, each done by a
real second process on real files. Whoever holds a session, an adapter, a search
index or a whole ``Engine`` must write to the file that is there now, or fail: a
write into a deleted file reports success and is gone.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Iterator
from contextlib import AbstractContextManager, closing
from pathlib import Path
from sqlite3 import connect
from typing import Any

import pytest
from sqlalchemy import text

from chaoscypher_core import Engine
from chaoscypher_core.adapters.sqlite import SqliteAdapter
from chaoscypher_core.adapters.sqlite import engine as engine_module
from chaoscypher_core.adapters.sqlite.engine import evict_engine, get_engine
from chaoscypher_core.adapters.sqlite.repos.search import SearchRepository
from chaoscypher_core.adapters.sqlite.session import get_session
from chaoscypher_core.exceptions import DatabaseReplacedError
from chaoscypher_core.models import NodeCreate
from chaoscypher_core.repo_factories import get_transaction_graph_repository


_ITEM = "system_template_item"

_RESTORE = """
import sys
from pathlib import Path
from chaoscypher_core.database.backup import restore_database
backup, live = map(Path, sys.argv[1:])
with open(live, "r+b") as file:  # what a restore replaces as a file: SQLite cannot read it
    file.write(b"not a database  " * 64)
restore_database(backup, live)
"""

_REBUILD = """
import shutil, sys
from pathlib import Path
from chaoscypher_core.database.engine import remove_database_dir
backup, live = map(Path, sys.argv[1:])
remove_database_dir(live.parent)
live.parent.mkdir()
shutil.copy(backup, live)
"""

_CHANGES = [_RESTORE, _RESTORE, _REBUILD]


class _Database:
    """A database, a copy of it, and the second process that puts the copy in its place."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "databases" / "one" / "app.db"
        self.path.parent.mkdir(parents=True)
        self._copy = folder / "copy.db"
        self.engine = Engine(str(self.path.parent), initialize_db=True)
        with closing(connect(self.path)) as conn:
            conn.execute("CREATE TABLE notes(x)")
            conn.execute(f"VACUUM INTO '{self._copy}'")

    def fold_log(self) -> None:
        """Empty the write-ahead log: a first page in it would hide the damage to the file's."""
        with closing(connect(self.path, timeout=0)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def replace(self, how: str, *, fold_log: bool = True) -> None:
        if fold_log:
            self.fold_log()
        before = self.path.stat().st_ino
        subprocess.run(  # noqa: S603 - this file's own scripts
            [sys.executable, "-c", how, str(self._copy), str(self.path)],
            check=True,
            capture_output=True,
            timeout=60,
        )
        assert self.path.stat().st_ino != before

    def on_disk(self, sql: str) -> set[Any]:
        """What a process that opens the file now reads."""
        with closing(connect(self.path)) as conn:
            return {row[0] for row in conn.execute(sql)}


@pytest.fixture
def database(tmp_path: Path) -> Iterator[_Database]:
    made = _Database(tmp_path)
    yield made
    made.engine.close()
    evict_engine(made.path)


def test_an_engine_that_read_before_each_change_writes_after_it(database: _Database) -> None:
    """``chaoscypher mcp``: one Engine for the life of the process; a read leaves its session open."""
    engine = database.engine
    for number, how in enumerate(_CHANGES):
        engine.expire_cached_rows()
        engine.list_nodes()
        engine.storage_adapter.count_workflows(database_name="one")
        database.replace(how)

        engine.expire_cached_rows()  # what the server does before each tool call
        engine.create_node(NodeCreate(label=f"n{number}", template_id=_ITEM))

        assert f"n{number}" in database.on_disk("SELECT label FROM graph_nodes")


def test_an_idle_adapter_and_index_follow_every_change(database: _Database) -> None:
    """The worker's own: held for life, idle between two tasks."""
    adapter = SqliteAdapter(str(database.path), "one")
    adapter.connect()
    held = get_engine(database.path)
    try:
        for number, how in enumerate(_CHANGES):
            assert adapter.session is not None
            adapter.session.execute(text("SELECT 1"))
            adapter.session.commit()
            database.replace(how)

            adapter.session.execute(text("INSERT INTO notes VALUES (:n)"), {"n": number})
            adapter.session.commit()
            with held.begin() as conn:
                conn.execute(text("INSERT INTO notes VALUES (:n)"), {"n": number + 100})

            assert database.on_disk("SELECT x FROM notes") == {number, number + 100}
    finally:
        adapter.disconnect()


@pytest.mark.parametrize("how", [_RESTORE, _REBUILD], ids=["restore", "rebuild"])
def test_a_transaction_the_change_cut_off_fails(database: _Database, how: str) -> None:
    """It wrote into the old file: its commit may not report success."""
    session = get_session(str(database.path))
    try:
        session.execute(text("SELECT 1"))
        session.commit()
        database.fold_log()
        session.execute(text("INSERT INTO notes VALUES ('lost')"))
        database.replace(how, fold_log=False)

        with pytest.raises(DatabaseReplacedError):
            session.commit()

        # The session goes on, on the new file.
        session.execute(text("INSERT INTO notes VALUES ('kept')"))
        session.commit()
        assert database.on_disk("SELECT x FROM notes") == {"kept"}
    finally:
        session.close()


def test_a_block_the_change_cut_off_fails(database: _Database) -> None:
    """The other ways to commit: ``adapter.transaction()``, an engine's own block, the search index's."""
    adapter = SqliteAdapter(str(database.path), "one")
    adapter.connect()
    held = get_engine(database.path)
    index = SearchRepository(held)
    insert = text("INSERT INTO notes VALUES ('lost')")

    def cut_off(block: AbstractContextManager[Any], writer: Any) -> None:
        with block as conn:
            (writer or conn).execute(insert)
            database.replace(_REBUILD, fold_log=False)

    try:
        with pytest.raises(DatabaseReplacedError):
            cut_off(adapter.transaction(), adapter.session)
        with pytest.raises(DatabaseReplacedError):
            cut_off(held.begin(), None)
        with pytest.raises(DatabaseReplacedError):
            cut_off(index._write_transaction(), None)
        with held.begin() as conn:
            conn.execute(text("INSERT INTO notes VALUES ('kept')"))
        assert database.on_disk("SELECT x FROM notes") == {"kept"}
    finally:
        adapter.disconnect()


def test_a_change_while_a_connection_opens_is_seen(
    database: _Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening one can wait a minute for a writer: the file it opened may be gone by then."""
    evict_engine(database.path)
    held = get_engine(database.path)
    changes = iter([_REBUILD])

    def replaced_meanwhile(_cursor: Any) -> None:
        for how in changes:
            database.replace(how)

    monkeypatch.setattr(engine_module, "_optimize_on_open", replaced_meanwhile)
    with held.connect() as conn:
        conn.execute(text("SELECT 1"))
    with held.begin() as conn:
        conn.execute(text("INSERT INTO notes VALUES ('kept')"))

    assert database.on_disk("SELECT x FROM notes") == {"kept"}


@pytest.mark.asyncio
async def test_a_tasks_adapters_share_its_session_after_a_change(database: _Database) -> None:
    """The worker keeps its engine; what a task opens gets the new one. Two sessions block each other."""
    worker = SqliteAdapter(str(database.path), "one")
    worker.connect()
    database.replace(_REBUILD)
    opened = SqliteAdapter(str(database.path), "one")
    opened.connect()
    graph = get_transaction_graph_repository(opened, "one")
    try:
        async with worker.session_scope() as scoped:
            assert opened.session is scoped
            assert graph.session is scoped
    finally:
        opened.disconnect()
        worker.disconnect()
