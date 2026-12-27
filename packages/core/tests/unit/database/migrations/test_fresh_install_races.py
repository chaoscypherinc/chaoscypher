# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A first build racing another process never loses a row and never becomes an upgrade.

Cortex and the worker start together, and ``chaoscypher upgrade`` or MCP
``apply_upgrade`` can run during a first start. Each scenario holds one process
at the point the race needs, from a second thread: ``flock`` locks one open file
description, so a second open in this process contends as another process would.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from typing import TYPE_CHECKING

import pytest
from structlog.testing import capture_logs

from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.repos import SearchRepository
from chaoscypher_core.database import engine as engine_mod
from chaoscypher_core.database.engine import get_db_path, init_database
from chaoscypher_core.database.migrations import startup as startup_mod
from chaoscypher_core.database.migrations.runner import (
    SchemaStart,
    current_revision,
    head_revision,
    pending_revisions,
    schema_start,
    upgrade_to,
)
from chaoscypher_core.database.migrations.startup import run_startup_migrations
from chaoscypher_core.database.migrations.state import UpgradeState, get_upgrade_state
from chaoscypher_core.database.migrations.upgrade import UpgradeService
from chaoscypher_core.exceptions import UnsupportedDatabaseLineageError
from chaoscypher_core.utils.filelock import held_lock, lock_file, unlock_file


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


NAME = "racy"

# Long enough for the other thread to reach the lock it waits on.
SETTLE_SECONDS = 0.5

CHAT_ROW = (
    "INSERT INTO chats (id, database_name, title, status, created_at, updated_at, "
    "message_count) VALUES ('c1', 'racy', 'kept', 'active', '2026-01-01', "
    "'2026-01-01', 0)"
)


def _unfinished(db: Path) -> None:
    """The baseline's tables with no version row: a first build that was cut short."""
    upgrade_to(db, "0001")
    with get_engine(db).begin() as conn:
        conn.exec_driver_sql("DELETE FROM alembic_version")
    assert schema_start(db) is SchemaStart.UNFINISHED


def _chats(db: Path) -> int:
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT count(*) FROM chats").fetchone()[0]


def _backups(db: Path) -> list[Path]:
    folder = db.parent / "backups"
    return sorted(folder.iterdir()) if folder.exists() else []


def _in_thread(target: Callable[[], object]) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            target()
        except BaseException as exc:  # recorded for the assertion
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


def test_a_row_committed_while_an_unfinished_schema_is_dropped_survives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A writer commits a row after the run classed the database unfinished, before the drop.

    The drop re-checks under its own write lock, so it finds the row and refuses;
    the run then upgrades the database as the unversioned install it now is.
    """
    db = get_db_path(NAME)
    _unfinished(db)
    classified = threading.Event()
    real_schema_start = startup_mod.schema_start

    def schema_start_then_signal(path: Path) -> SchemaStart:
        start = real_schema_start(path)
        classified.set()
        return start

    monkeypatch.setattr(startup_mod, "schema_start", schema_start_then_signal)
    writer = sqlite3.connect(db, isolation_level=None, timeout=30)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute(CHAT_ROW)

    thread, errors = _in_thread(lambda: run_startup_migrations(db, auto_apply_destructive=True))
    assert classified.wait(30)
    time.sleep(SETTLE_SECONDS)
    writer.execute("COMMIT")
    writer.close()
    thread.join(60)

    assert errors == []
    assert _chats(db) == 1
    assert current_revision(db) == head_revision()
    state = get_upgrade_state(db)
    assert state.last_backup is not None
    assert [str(path) for path in _backups(db)] == [state.last_backup]


def _waiter_after(holder_work: Callable[[], None]) -> None:
    """Run ``init_database`` while the init lock is held, then release it after ``holder_work``."""
    db = get_db_path(NAME)
    db.parent.mkdir(parents=True, exist_ok=True)
    with open(db.parent / ".init.lock", "w") as held:
        lock_file(held, blocking=False)
        holder_work()
        thread, errors = _in_thread(lambda: init_database(NAME))
        time.sleep(SETTLE_SECONDS)
        assert thread.is_alive(), "init_database did not wait on the held init lock"
        unlock_file(held)
    thread.join(60)
    assert errors == []


def test_waiting_for_another_processs_start_is_a_warning() -> None:
    """The CLI and a stdio server show nothing below a warning: a long wait looked hung."""
    with capture_logs() as logs:
        _waiter_after(lambda: None)
    [waited] = [e for e in logs if e["event"] == "waiting_for_another_process_initialization"]
    assert waited["log_level"] == "warning"


def test_a_waiter_after_a_killed_first_build_gets_a_built_database() -> None:
    db = get_db_path(NAME)

    _waiter_after(lambda: _unfinished(db))

    assert current_revision(db) == head_revision()
    assert get_upgrade_state(db) == UpgradeState(ready=True)
    assert _backups(db) == []


def test_a_waiter_after_a_real_upgrade_keeps_the_notice() -> None:
    db = get_db_path(NAME)

    def real_upgrade() -> None:
        upgrade_to(db, "0018")
        run_startup_migrations(db, auto_apply_destructive=True)

    _waiter_after(real_upgrade)

    state = get_upgrade_state(db)
    assert state.data_changing is True
    assert state.last_applied
    assert state.last_backup is not None
    assert UpgradeService(NAME).pending().last_backup == state.last_backup


def test_a_run_with_nothing_pending_keeps_a_real_upgrades_record() -> None:
    db = get_db_path(NAME)
    upgrade_to(db, "0018")
    run_startup_migrations(db, auto_apply_destructive=True)
    recorded = get_upgrade_state(db)
    assert recorded.data_changing is True

    run_startup_migrations(db)

    assert get_upgrade_state(db) == recorded


def test_a_run_with_nothing_pending_clears_a_stale_blocked_state() -> None:
    """A blocked record whose migrations were since applied elsewhere must not block forever."""
    from chaoscypher_core.database.migrations.state import set_upgrade_state

    db = get_db_path(NAME)
    run_startup_migrations(db)
    set_upgrade_state(db, ready=False, blocked_on=["0019"], last_backup=None, message="stale")

    run_startup_migrations(db)

    assert get_upgrade_state(db).ready is True


def test_apply_racing_a_first_start_neither_backs_up_nor_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``chaoscypher upgrade`` during Cortex's first build waits, then finds nothing to do."""
    db = get_db_path(NAME)
    building = threading.Event()
    release = threading.Event()
    real_upgrade = startup_mod.upgrade_to_head

    def held_upgrade(path: Path) -> None:
        building.set()
        assert release.wait(30)
        real_upgrade(path)

    monkeypatch.setattr(startup_mod, "upgrade_to_head", held_upgrade)
    first_start, start_errors = _in_thread(lambda: run_startup_migrations(db))
    assert building.wait(30)
    results: list[object] = []
    applier, apply_errors = _in_thread(lambda: results.append(UpgradeService(NAME).apply()))
    time.sleep(SETTLE_SECONDS)
    release.set()
    first_start.join(60)
    applier.join(60)

    assert start_errors == []
    assert apply_errors == []
    assert results[0].backup_path is None  # type: ignore[attr-defined]
    assert current_revision(db) == head_revision()
    assert get_upgrade_state(db) == UpgradeState(ready=True)
    assert _backups(db) == []


def test_search_triggers_survive_rebuilding_an_unfinished_database() -> None:
    """A search index opened on the unfinished database keeps feeding from document_chunks."""
    db = get_db_path(NAME)
    _unfinished(db)
    SearchRepository(engine=get_engine(db), vector_dim=8, embedding_model="test")

    run_startup_migrations(db)

    with get_engine(db).connect() as conn:
        triggers = {
            row[0]
            for row in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger' "
                "AND name LIKE 'fulltext_chunks_from_document_%'"
            )
        }
    assert triggers == {
        "fulltext_chunks_from_document_ai",
        "fulltext_chunks_from_document_au",
        "fulltext_chunks_from_document_ad",
    }


def test_apply_to_an_unversioned_database_stamps_it_before_upgrading() -> None:
    """Rows with no version: apply stamps at the baseline, backs up and keeps the rows."""
    db = get_db_path(NAME)
    upgrade_to(db, "0001")
    with get_engine(db).begin() as conn:
        conn.exec_driver_sql(CHAT_ROW)
        conn.exec_driver_sql("DELETE FROM alembic_version")
    expected = [rev for rev in pending_revisions(db) if rev != "0001"]

    result = UpgradeService(NAME).apply()

    assert result.applied == expected
    assert result.backup_path is not None
    assert current_revision(db) == head_revision()
    assert _chats(db) == 1


def test_apply_after_an_earlier_upgrade_takes_its_own_backup() -> None:
    """The record an earlier upgrade keeps (for its notice) never stands in for a new backup."""
    from chaoscypher_core.database.migrations.runner import downgrade_to

    db = get_db_path(NAME)
    upgrade_to(db, "0018")
    run_startup_migrations(db, auto_apply_destructive=True)
    earlier = get_upgrade_state(db).last_backup
    assert earlier is not None
    downgrade_to(db, "0024")  # a release later: migrations pending again
    pending = pending_revisions(db)  # derived, so a new head never breaks the test
    assert pending

    result = UpgradeService(NAME).apply()

    assert result.applied == pending
    assert result.backup_path is not None
    assert result.backup_path != earlier
    assert get_upgrade_state(db).last_backup == result.backup_path


def _runs_at_once(monkeypatch: pytest.MonkeyPatch, opens: list[Callable[[], object]]) -> int:
    """The most database preparations that ran at the same time over ``opens``.

    The second open starts while the first prepares, so it waits on the first one's
    lock file; the third starts once the second is preparing.
    """
    guard = threading.Lock()
    running = 0
    most = 0
    begun = [threading.Event() for _ in opens]
    calls = 0
    real_prepare = engine_mod.prepare_database

    def slow_prepare(*args: object, **kwargs: object) -> bool:
        nonlocal running, most, calls
        with guard:
            running += 1
            most = max(most, running)
            begun[calls].set()
            calls += 1
        time.sleep(SETTLE_SECONDS * 2)
        try:
            return real_prepare(*args, **kwargs)  # type: ignore[arg-type]
        finally:
            with guard:
                running -= 1

    monkeypatch.setattr(engine_mod, "prepare_database", slow_prepare)
    started = []
    for index, target in enumerate(opens):
        started.append(_in_thread(target))
        if index != 0 or len(opens) == 2:
            continue
        assert begun[0].wait(30)
        started.append(_in_thread(opens[1]))
        assert begun[1].wait(30)
        started.append(_in_thread(opens[2]))
        break
    for thread, errors in started:
        thread.join(60)
        assert errors == []
    return most


def test_three_processes_starting_together_never_prepare_one_database_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first finishes while the second waits, then a third starts: still one at a time.

    ``init_database`` once removed its lock file at the end. ``flock`` holds the inode, so
    the waiter then held the removed file and the newcomer a fresh one, both "locked".
    """
    assert _runs_at_once(monkeypatch, [lambda: init_database(NAME)] * 3) == 1
    assert (get_db_path(NAME).parent / ".init.lock").exists()


def test_a_database_opened_by_two_names_takes_one_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A database file reached through a link and by its own path is prepared once at a time."""
    real = get_db_path(NAME)
    real.parent.mkdir(parents=True)
    real.touch()
    linked = get_db_path("linked")
    linked.parent.mkdir(parents=True)
    linked.symlink_to(real)

    opens: list[Callable[[], object]] = [
        lambda: init_database(NAME),
        lambda: init_database("linked"),
    ]
    assert _runs_at_once(monkeypatch, opens) == 1


def test_two_upgrades_of_a_database_under_two_names_run_one_at_a_time(tmp_path: Path) -> None:
    real = tmp_path / "real" / "app.db"
    real.parent.mkdir()
    real.touch()
    linked = tmp_path / "app.db"
    linked.symlink_to(real)

    with startup_mod.upgrade_lock(real):
        entered = threading.Event()

        def open_linked() -> None:
            with startup_mod.upgrade_lock(linked):
                entered.set()

        thread, errors = _in_thread(open_linked)
        assert not entered.wait(SETTLE_SECONDS), "both held the upgrade lock"
    thread.join(30)
    assert errors == []
    assert entered.is_set()


def test_a_waiter_whose_lock_file_was_deleted_takes_the_new_one(tmp_path: Path) -> None:
    """Deleting a database folder takes its lock files: whoever waited must not hold a ghost."""
    lock_path = tmp_path / "db" / ".init.lock"
    entered = threading.Event()
    leave = threading.Event()

    def wait_for_it() -> None:
        with held_lock(lock_path):
            entered.set()
            assert leave.wait(30)

    with held_lock(lock_path):
        thread, errors = _in_thread(wait_for_it)
        time.sleep(SETTLE_SECONDS)
        lock_path.unlink()
    assert entered.wait(30)
    with open(lock_path, "w") as newcomer, pytest.raises(BlockingIOError):
        lock_file(newcomer, blocking=False)
    leave.set()
    thread.join(30)
    assert errors == []


def test_rows_in_tables_this_version_does_not_know_are_refused() -> None:
    """A database with no version row whose only data sits under old table names.

    It was classed as an unfinished first build and built again beside its data.
    """
    db = get_db_path(NAME)
    _unfinished(db)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE knowledge_nodes (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO knowledge_nodes VALUES ('n1')")
    with pytest.raises(UnsupportedDatabaseLineageError, match="knowledge_nodes"):
        run_startup_migrations(db)
    with pytest.raises(UnsupportedDatabaseLineageError, match="knowledge_nodes"):
        UpgradeService(NAME).apply()
    assert pending_revisions(db)[0] == "0001"


def test_an_unfinished_build_with_a_filled_search_index_is_still_built(tmp_path: Path) -> None:
    """The search index's own tables are not unknown data, whatever they hold."""
    db = tmp_path / "searched.db"
    _unfinished(db)
    SearchRepository(engine=get_engine(db), vector_dim=8, embedding_model="test")
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO search_metadata (key, value) VALUES ('k', 'v')")
    run_startup_migrations(db)
    assert current_revision(db) == head_revision()
