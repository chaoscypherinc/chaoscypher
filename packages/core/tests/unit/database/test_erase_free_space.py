# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The one compaction of a database an older build kept memories in (``sqlite/erasure.py``)."""

from __future__ import annotations

import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
import structlog

from chaoscypher_core.adapters.sqlite import erasure
from chaoscypher_core.adapters.sqlite.engine import evict_engine, get_engine
from chaoscypher_core.adapters.sqlite.erasure import Compaction
from chaoscypher_core.database.engine import prepare_database


WORD = b"zubrowkagrad"


class _EngineOver:
    """An engine whose raw connection is ``con``."""

    def __init__(self, engine: object, con: object) -> None:
        self._engine = engine
        self.driver_connection = con

    def raw_connection(self) -> _EngineOver:
        return self

    def close(self) -> None:
        """The test closes ``con``."""

    def __getattr__(self, name: str) -> object:
        return getattr(self._engine, name)


def _done(db: Path) -> bool:
    with get_engine(db).begin() as conn:
        return erasure.free_space_erased(conn)


def _old_database(tmp_path: Path, *, memory: bool = True, rows: int = 200) -> Path:
    """A database as an older build left it: deleted text in the free space, never compacted."""
    db = tmp_path / "databases" / "notes" / "app.db"
    db.parent.mkdir(parents=True)
    prepare_database(db, "notes")
    evict_engine(db)
    with closing(sqlite3.connect(db)) as con:
        con.execute("DELETE FROM search_metadata")
        con.execute("CREATE TABLE old (t TEXT)")
        con.executemany("INSERT INTO old VALUES (?)", [(WORD.decode() * 100,)] * rows)
        if memory:
            con.execute(
                "INSERT INTO memory_audit (id, database_name, at, action, handle, facts_removed,"
                " facts_kept) VALUES ('a', 'notes', '2026-12-01', 'forget', 'abcdef', 0, 0)"
            )
        con.commit()
        con.execute("PRAGMA secure_delete = OFF")
        con.execute("DROP TABLE old")
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert WORD in db.read_bytes()
    return db


def test_the_first_open_compacts_it_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = _old_database(tmp_path)
    prepare_database(db, "notes")
    assert _done(db)
    assert all(WORD not in f.read_bytes() for f in db.parent.iterdir() if f.is_file())

    monkeypatch.setattr(erasure, "erase_free_space", lambda *_a, **_k: pytest.fail("ran again"))
    prepare_database(db, "notes")


def test_a_new_database_is_not_rewritten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(erasure, "_rewrite", lambda *_a: pytest.fail("rewritten"))
    db = tmp_path / "databases" / "notes" / "app.db"
    db.parent.mkdir(parents=True)
    prepare_database(db, "notes")
    assert _done(db)


def test_memories_deleted_as_sources_before_the_upgrade_go_too(tmp_path: Path) -> None:
    """Nothing but free pages tells of them: no memory row, no audit row."""
    db = _old_database(tmp_path, memory=False)
    prepare_database(db, "notes")
    assert _done(db)
    assert WORD not in db.read_bytes()


def test_a_disk_that_fills_up_is_not_called_busy(tmp_path: Path) -> None:
    db = _old_database(tmp_path)
    engine = get_engine(db)
    full = sqlite3.OperationalError("database or disk is full")
    full.sqlite_errorcode = sqlite3.SQLITE_FULL

    class FullDisk:
        def __init__(self, con: sqlite3.Connection) -> None:
            self._con = con

        def execute(self, sql: str) -> sqlite3.Cursor:
            if sql == "VACUUM":
                raise full
            return self._con.execute(sql)

        def __getattr__(self, name: str) -> object:
            return getattr(self._con, name)

    with closing(sqlite3.connect(db)) as con, pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            erasure,
            "get_engine",
            lambda _p: _EngineOver(engine, FullDisk(con)),
        )
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            erasure.erase_free_space(db)
    assert not _done(db)


def test_a_large_one_waits_for_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = _old_database(tmp_path)
    monkeypatch.setattr(erasure, "AUTO_COMPACT_MAX_BYTES", 1000)
    prepare_database(db, "notes")
    assert not _done(db)
    assert erasure.erase_free_space(db) is Compaction.DONE
    assert _done(db)


def test_a_full_disk_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = _old_database(tmp_path)
    usage = shutil.disk_usage(tmp_path)._replace(free=db.stat().st_size)
    monkeypatch.setattr(erasure.shutil, "disk_usage", lambda _path: usage)
    assert erasure.erase_free_space(db) is Compaction.NO_ROOM
    assert not _done(db)


def test_a_database_another_process_writes_is_left_for_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _old_database(tmp_path)
    monkeypatch.setattr(erasure, "_COMPACT_WAIT_MS", 50)
    with closing(sqlite3.connect(db, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        assert erasure.erase_free_space(db) is Compaction.BUSY
        writer.execute("ROLLBACK")
    assert not _done(db)
    assert erasure.erase_free_space(db) is Compaction.DONE


def test_a_reader_that_keeps_the_log_delays_the_end_and_not_the_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _old_database(tmp_path)
    with closing(sqlite3.connect(db, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM memory_audit").fetchone()
        with structlog.testing.capture_logs() as logs:
            prepare_database(db, "notes")
            assert not _done(db)
            monkeypatch.setattr(erasure, "_rewrite", lambda *_a: pytest.fail("rewritten again"))
            prepare_database(db, "notes")
        assert not _done(db)
        (pending,) = [e for e in logs if e["event"] == "database_compaction_pending"]
        assert pending["reason"] == "read_elsewhere"
        assert "close the other program" in pending["action"]
        assert erasure.erase_free_space(db) is Compaction.READ_ELSEWHERE
        with get_engine(db).connect() as conn:
            assert erasure.old_text_left(conn) == "old_pages"
        reader.execute("COMMIT")
    prepare_database(db, "notes")
    assert _done(db)
    assert all(WORD not in f.read_bytes() for f in db.parent.iterdir() if f.is_file())


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL")
def test_a_kill_part_way_leaves_it_whole_and_owed(tmp_path: Path) -> None:
    db = _old_database(tmp_path, rows=60_000)
    child = subprocess.Popen(  # noqa: S603  -- fixed command, our own interpreter
        [
            sys.executable,
            "-c",
            "import sys, pathlib; from chaoscypher_core.adapters.sqlite.erasure import "
            "erase_free_space; print('go', flush=True); erase_free_space(pathlib.Path(sys.argv[1]))",
            str(db),
        ],
        stdout=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)},
    )
    assert child.stdout is not None
    child.stdout.readline()
    time.sleep(0.05)
    child.send_signal(signal.SIGKILL)
    child.wait()

    with closing(sqlite3.connect(db)) as con:
        assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    prepare_database(db, "notes")
    assert _done(db)
    assert WORD not in db.read_bytes()
