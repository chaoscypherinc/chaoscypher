# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A database put back to before an upgrade stays there until a person chooses.

The rollback marked the database ready, so the running version went on over the older
schema, and its next start applied the very upgrade that had been rolled back.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from chaoscypher_core.adapters.sqlite.engine import dispose_all_engines, get_engine
from chaoscypher_core.database.backup import connect_read_only, vacuum_into
from chaoscypher_core.database.migrations.gate import restore_mark, serving_state
from chaoscypher_core.database.migrations.runner import current_revision, pending_revisions
from chaoscypher_core.database.migrations.runner import upgrade_to
from chaoscypher_core.database.migrations.startup import run_startup_migrations
from chaoscypher_core.database.migrations.state import (
    PUT_BACK_MESSAGE,
    get_upgrade_state,
    read_record,
    record_successful_upgrade,
    set_upgrade_state,
)
from chaoscypher_core.database.migrations.upgrade import UpgradeService
from chaoscypher_core.exceptions import OperationError
from chaoscypher_core.services.backup import BackupService


OLD = "0028"


@pytest.fixture
def live(tmp_path: Path) -> Path:
    """An upgraded database, and beside it the backup from before (revision ``OLD``)."""
    db = tmp_path / "databases" / "db1" / "app.db"
    db.parent.mkdir(parents=True)
    upgrade_to(db, OLD)
    with get_engine(db).begin() as conn:
        # A row, so this is an install and not a build that was cut short.
        conn.exec_driver_sql("CREATE TABLE kept (val TEXT)")
        conn.exec_driver_sql("INSERT INTO kept VALUES ('mine')")
    get_upgrade_state(db)
    backup = _backup(tmp_path)
    backup.parent.mkdir(parents=True)
    with contextlib.closing(connect_read_only(db)) as conn:
        vacuum_into(conn, backup)
    run_startup_migrations(db)
    assert get_upgrade_state(db).ready
    record_successful_upgrade(db, applied=["x"], last_backup=str(backup), data_changing=True)
    return db


def _backup(tmp_path: Path) -> Path:
    return tmp_path / "backups" / "db1" / "app_20260101_000000.db"


def _service(db: Path, monkeypatch: pytest.MonkeyPatch) -> UpgradeService:
    monkeypatch.setattr(
        "chaoscypher_core.database.migrations.upgrade.get_db_path", lambda _name: db
    )
    return UpgradeService("db1")


def _put_back(how: str, db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if how == "rollback":
        _service(db, monkeypatch).rollback()
    else:
        BackupService(str(tmp_path)).restore_backup("db1", _backup(tmp_path).name)


@pytest.mark.parametrize("how", ["rollback", "restore"])
def test_no_start_upgrades_it_again(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    _put_back(how, live, tmp_path, monkeypatch)
    for _start in range(2):
        state = get_upgrade_state(live)
        assert (state.ready, state.put_back) == (False, True)
        assert state.message == PUT_BACK_MESSAGE
        assert state.blocked_on == pending_revisions(live)
        assert state.last_backup is None
        assert current_revision(live) == OLD
        dispose_all_engines()
        run_startup_migrations(live, auto_apply_destructive=True)


def test_a_person_can_choose_to_upgrade_again(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_back("rollback", live, tmp_path, monkeypatch)
    service = _service(live, monkeypatch)
    assert service.pending().put_back

    applied = service.apply()

    assert applied.backup_path is not None
    assert Path(applied.backup_path).exists()
    assert pending_revisions(live) == []
    state = get_upgrade_state(live)
    assert (state.ready, state.put_back) == (True, False)


def test_a_failed_second_upgrade_still_waits_for_a_choice(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _put_back("rollback", live, tmp_path, monkeypatch)

    def _fail(_db: Path) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr("chaoscypher_core.database.migrations.upgrade.upgrade_to_head", _fail)
    with pytest.raises(RuntimeError, match="boom"):
        _service(live, monkeypatch).apply()
    run_startup_migrations(live)
    state = get_upgrade_state(live)
    assert state.put_back
    assert state.last_backup is not None  # the one the failed upgrade took


def test_the_older_version_opens_it_and_the_next_upgrade_is_an_ordinary_one(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The older version has nothing pending; it marks the row ready, and knows no ``put_back``."""
    _put_back("rollback", live, tmp_path, monkeypatch)
    with get_engine(live).begin() as conn:
        conn.exec_driver_sql(
            "UPDATE chaoscypher_upgrade_state SET ready = 1, blocked_on = '[]', message = ''"
        )
    assert get_upgrade_state(live).ready
    assert not get_upgrade_state(live).put_back
    run_startup_migrations(live)
    assert pending_revisions(live) == []


def test_a_restored_backup_of_this_version_is_ready(live: Path, tmp_path: Path) -> None:
    """A block recorded inside the backup, with nothing pending in it, does not come back."""
    service = BackupService(str(tmp_path))
    set_upgrade_state(live, ready=False, blocked_on=["x"], last_backup=None, message="old")
    made = service.create_backup("db1")
    service.restore_backup("db1", made["filename"])
    state = get_upgrade_state(live)
    assert (state.ready, state.put_back) == (True, False)


def test_a_restore_that_fails_blocks_nothing(live: Path, tmp_path: Path) -> None:
    _backup(tmp_path).write_bytes(b"not a database" * 100)
    with pytest.raises(Exception, match="Invalid backup file"):
        BackupService(str(tmp_path)).restore_backup("db1", _backup(tmp_path).name)
    run_startup_migrations(live)
    assert get_upgrade_state(live).ready


def test_a_block_that_cannot_be_written_is_made_up_for_at_the_next_start(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _locked(*_args: object, **_kwargs: object) -> None:
        msg = "database is locked"
        raise RuntimeError(msg)

    with monkeypatch.context() as patched:
        patched.setattr(
            "chaoscypher_core.database.migrations.startup.set_upgrade_state", _locked
        )
        with pytest.raises(RuntimeError, match="locked"):
            _put_back("restore", live, tmp_path, monkeypatch)
    run_startup_migrations(live)
    assert get_upgrade_state(live).put_back
    assert current_revision(live) == OLD


def _killed_restore(where: str, call: str) -> None:
    """Run ``call`` in a process that is killed the moment it reaches ``where``."""
    module, name = where.rsplit(".", 1)
    code = textwrap.dedent(
        f"""
        import importlib, os, signal
        from chaoscypher_core.database.migrations import upgrade
        from chaoscypher_core.services.backup import BackupService
        module = importlib.import_module({module!r})
        setattr(module, {name!r}, lambda *_a, **_k: os.kill(os.getpid(), signal.SIGKILL))
        {call}
        """
    )
    dispose_all_engines()
    done = subprocess.run([sys.executable, "-c", code], env=os.environ.copy(), check=False)
    assert done.returncode == -signal.SIGKILL


_kills = pytest.mark.skipif(sys.platform == "win32", reason="kills a process with SIGKILL")


@_kills
@pytest.mark.parametrize(
    "where",
    [
        "chaoscypher_core.database.backup._dispose_engines",
        "chaoscypher_core.database.backup._shrink_wal",
        "chaoscypher_core.database.migrations.startup._settle_restored",
    ],
)
def test_a_kill_around_the_copy_blocks_only_a_database_that_was_replaced(
    live: Path, tmp_path: Path, where: str
) -> None:
    before = get_upgrade_state(live)
    call = f"BackupService({str(tmp_path)!r}).restore_backup('db1', {_backup(tmp_path).name!r})"
    _killed_restore(where, call)
    copied = not where.endswith("_dispose_engines")
    assert (current_revision(live) == OLD) is copied
    # Until a start has sorted it out, no gate lets anyone in.
    assert not serving_state(live).ready

    run_startup_migrations(live)

    assert not restore_mark(live).exists()
    if copied:
        assert get_upgrade_state(live).put_back
        assert current_revision(live) == OLD
    else:
        assert get_upgrade_state(live) == before
        assert serving_state(live).ready


@_kills
def test_a_rollback_killed_before_the_copy_can_be_tried_again(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next start wrote "put back" over the reason, and dropped the backup to go back to."""
    pending_from = _backup(tmp_path)
    with contextlib.closing(connect_read_only(pending_from)) as conn:
        restore = live.with_name("behind.db")
        vacuum_into(conn, restore)
    dispose_all_engines()
    for suffix in ("-wal", "-shm"):
        live.with_name(f"{live.name}{suffix}").unlink(missing_ok=True)
    restore.replace(live)
    failed = {
        "ready": False,
        "blocked_on": pending_revisions(live),
        "last_backup": str(pending_from),
        "message": "The database upgrade failed: boom",
    }
    set_upgrade_state(live, **failed)
    call = (
        "service = upgrade.UpgradeService('db1'); service.db_path = __import__('pathlib')"
        f".Path({str(live)!r}); service.rollback()"
    )
    _killed_restore("chaoscypher_core.database.backup._copy_into_live", call)

    def _fails_again(_path: Path) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    with monkeypatch.context() as patched:
        patched.setattr(
            "chaoscypher_core.database.migrations.startup.upgrade_to_head", _fails_again
        )
        with contextlib.suppress(RuntimeError):
            run_startup_migrations(live)

    state = get_upgrade_state(live)
    assert not state.put_back
    assert "boom" in state.message
    assert state.last_backup is not None
    _service(live, monkeypatch).rollback()
    assert get_upgrade_state(live).put_back


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
@pytest.mark.parametrize(
    "where",
    [
        "chaoscypher_core.database.backup._shrink_wal",
        "chaoscypher_core.services.backup._prune_safety_copies",
    ],
)
def test_an_error_after_the_copy_still_blocks(
    live: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    error: type[BaseException],
) -> None:
    """Ctrl-C after the copy took the mark away, and the next start upgraded again."""

    def _raise(*_args: object) -> None:
        raise error

    with monkeypatch.context() as patched:
        patched.setattr(where, _raise)
        with pytest.raises(error):
            _put_back("restore", live, tmp_path, monkeypatch)
    assert get_upgrade_state(live).put_back
    run_startup_migrations(live)
    assert current_revision(live) == OLD
    # The state it replaced is kept: the restore did happen.
    assert list(live.parent.glob("app.db.pre_restore_*"))


def test_a_person_can_upgrade_over_a_restore_that_was_cut_short(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Maintenance page works without a restart."""
    restore_mark(live).write_text(json.dumps(read_record(live)), encoding="utf-8")
    service = _service(live, monkeypatch)
    assert not service.pending().ready
    service.apply()
    assert service.pending().ready
    assert get_upgrade_state(live).last_backup is not None


def test_an_unreadable_database_can_be_restored_after_a_failed_try(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark a failed try leaves must not stand in the way of the next one."""
    dispose_all_engines()
    for suffix in ("-wal", "-shm"):
        live.with_name(f"{live.name}{suffix}").unlink(missing_ok=True)
    live.write_bytes(b"not a database any more" * 500)

    def _full(*_args: object) -> None:
        msg = "disk full"
        raise OSError(msg)

    with monkeypatch.context() as patched:
        patched.setattr("chaoscypher_core.database.backup._replace_file", _full)
        with pytest.raises(OSError, match="disk full"):
            _put_back("restore", live, tmp_path, monkeypatch)
    _put_back("restore", live, tmp_path, monkeypatch)
    assert get_upgrade_state(live).put_back


def test_a_database_that_cannot_be_read_for_now_keeps_the_mark(
    live: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Locked for a moment, it passed for "never restored", and the start upgraded it again."""
    restore_mark(live).write_text(json.dumps(read_record(live)), encoding="utf-8")
    with get_engine(live).begin() as conn:
        conn.exec_driver_sql(f"UPDATE alembic_version SET version_num = '{OLD}'")
    with monkeypatch.context() as patched:
        patched.setattr(
            "chaoscypher_core.database.migrations.startup.read_record", lambda _path: None
        )
        with pytest.raises(OperationError, match="cannot be read"):
            run_startup_migrations(live)
    assert restore_mark(live).exists()
    assert current_revision(live) == OLD

    run_startup_migrations(live)
    assert get_upgrade_state(live).put_back
    assert current_revision(live) == OLD


def test_a_database_damaged_after_a_cut_short_restore_can_still_be_restored(
    live: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start stops at the mark then; a restore is the way out, so it must not."""
    restore_mark(live).write_text(json.dumps(read_record(live)), encoding="utf-8")
    dispose_all_engines()
    for suffix in ("-wal", "-shm"):
        live.with_name(f"{live.name}{suffix}").unlink(missing_ok=True)
    live.write_bytes(b"not a database any more" * 500)
    _put_back("restore", live, tmp_path, monkeypatch)
    assert get_upgrade_state(live).put_back
    assert not restore_mark(live).exists()


def test_ready_means_nothing_is_pending(live: Path) -> None:
    """A record that says ready over an older schema let the app serve it."""
    assert serving_state(live).ready
    with get_engine(live).begin() as conn:
        conn.exec_driver_sql(f"UPDATE alembic_version SET version_num = '{OLD}'")
    state = serving_state(live)
    assert not state.ready
    assert state.blocked_on == pending_revisions(live)
    assert get_upgrade_state(live).ready  # asking changes nothing


def test_a_database_with_no_schema_yet_is_no_reason_to_wait(tmp_path: Path) -> None:
    assert serving_state(tmp_path / "app.db").ready
