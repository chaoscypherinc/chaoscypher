# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``BackupService.restore_backup``: whole or not at all, with a copy of what it replaced.

The restore used to overwrite ``app.db`` as a file. A connection still open on it
(another process's, or one checked out of the pool) then wrote its stale pages into
the restored database, and a full disk or a kill left half a database.
"""

from __future__ import annotations

import contextlib
import shutil
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaoscypher_core.database.backup import restore_database
from chaoscypher_core.exceptions import InsufficientStorageError, OperationError
from chaoscypher_core.services.backup import BackupService


def _open_wal_db(db_path: Path, *rows: str) -> sqlite3.Connection:
    """Create a WAL-mode database holding ``rows``; the open connection keeps its WAL."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (val TEXT)")
    conn.executemany("INSERT INTO t VALUES (?)", [(row,) for row in rows])
    conn.commit()
    return conn


def _rows(db_path: Path) -> set[str]:
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return {row[0] for row in conn.execute("SELECT val FROM t")}


def _live(tmp_path: Path) -> Path:
    return tmp_path / "databases" / "db1" / "app.db"


def _safety_copies(tmp_path: Path, kind: str = "pre_restore") -> list[Path]:
    """The copies restores put aside, oldest first."""
    found = _live(tmp_path).parent.glob(f"app.db.{kind}_*")
    return sorted(path for path in found if not path.name.endswith(("-wal", "-shm")))


def test_open_connection_goes_on_with_the_restored_content(tmp_path: Path) -> None:
    """A connection held across the restore neither keeps nor brings back the old content."""
    service = BackupService(str(tmp_path))
    holder = _open_wal_db(_live(tmp_path), "pre-backup")
    try:
        created = service.create_backup("db1")
        holder.execute("INSERT INTO t VALUES ('wal-only')")
        holder.commit()

        result = service.restore_backup("db1", created["filename"])

        assert result["database"] == "db1"
        assert result["restored_from"] == created["filename"]
        assert {row[0] for row in holder.execute("SELECT val FROM t")} == {"pre-backup"}
        holder.execute("INSERT INTO t VALUES ('after')")
        holder.commit()
    finally:
        holder.close()  # its close-time checkpoint wrote the old pages back

    assert _rows(_live(tmp_path)) == {"pre-backup", "after"}
    # The safety copy has the commit that was only in the WAL.
    assert [_rows(path) for path in _safety_copies(tmp_path)] == [{"pre-backup", "wal-only"}]
    assert result["safety_copy"] == _safety_copies(tmp_path)[0].name


def test_restore_that_cannot_get_the_lock_changes_nothing(tmp_path: Path) -> None:
    """A writer that never finishes ends the restore with an error, not a hang or a half copy."""
    live, backup = tmp_path / "app.db", tmp_path / "backup.db"
    _open_wal_db(backup, "backup").close()
    writer = _open_wal_db(live, "live")
    try:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(OperationError, match="busy"):
            restore_database(backup, live, lock_wait_seconds=0.05)
        writer.rollback()
    finally:
        writer.close()

    assert _rows(live) == {"live"}


def test_restore_disposes_pooled_engines_before_and_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Idle pooled connections are closed first, ones opened meanwhile afterwards."""
    from chaoscypher_core.adapters.sqlite import engine as engine_module

    live, backup = tmp_path / "app.db", tmp_path / "backup.db"
    _open_wal_db(backup, "backup").close()
    _open_wal_db(live, "live").close()
    seen: list[set[str]] = []
    monkeypatch.setattr(engine_module, "dispose_all_engines", lambda: seen.append(_rows(live)))

    restore_database(backup, live)

    assert seen == [{"live"}, {"backup"}]


@pytest.mark.parametrize("sidecar", [False, True])
def test_unreadable_database_can_be_restored(tmp_path: Path, sidecar: bool) -> None:
    """The database a restore is most needed for; its bytes are kept as they were."""
    service = BackupService(str(tmp_path))
    live = _live(tmp_path)
    _open_wal_db(live, "pre-backup").close()
    created = service.create_backup("db1")
    live.write_bytes(b"not a database any more" * 500)
    if sidecar:
        live.with_name("app.db-wal").write_bytes(b"stale frames" * 100)

    service.restore_backup("db1", created["filename"])

    assert _rows(live) == {"pre-backup"}
    [safety] = _safety_copies(tmp_path, "unreadable")
    assert safety.read_bytes().startswith(b"not a database any more")
    assert safety.with_name(f"{safety.name}-wal").exists() is sidecar
    assert not _safety_copies(tmp_path)
    assert not live.with_name("app.db.restoring").exists()


@pytest.mark.parametrize("page_size", [1024, 8192])
def test_backup_with_another_page_size_goes_through_sqlite_too(
    tmp_path: Path, page_size: int
) -> None:
    """A WAL database keeps its page size, so the backup is converted, not the file replaced."""
    live, backup = tmp_path / "app.db", tmp_path / "backup.db"
    with contextlib.closing(sqlite3.connect(str(backup))) as conn:
        conn.execute(f"PRAGMA page_size={page_size}")
        conn.execute("CREATE TABLE t (val TEXT)")
        conn.execute("INSERT INTO t VALUES ('backup')")
        conn.commit()
    holder = _open_wal_db(live, "live")
    inode = live.stat().st_ino
    try:
        restore_database(backup, live)
        assert {row[0] for row in holder.execute("SELECT val FROM t")} == {"backup"}
    finally:
        holder.close()

    assert live.stat().st_ino == inode
    assert _rows(live) == {"backup"}
    assert not live.with_name("app.db.converting").exists()


def test_missing_database_is_restored_without_a_safety_copy(tmp_path: Path) -> None:
    """Nothing to copy aside: the restore still works and says so."""
    service = BackupService(str(tmp_path))
    _open_wal_db(_live(tmp_path), "pre-backup").close()
    created = service.create_backup("db1")
    _live(tmp_path).unlink()

    result = service.restore_backup("db1", created["filename"])

    assert result["safety_copy"] is None
    assert _rows(_live(tmp_path)) == {"pre-backup"}


@pytest.mark.parametrize("damage", ["empty", "torn"])
def test_damaged_backup_is_refused_before_anything_changes(tmp_path: Path, damage: str) -> None:
    """An empty file is a valid SQLite database, and a torn one opens: neither may win."""
    service = BackupService(str(tmp_path))
    live = _live(tmp_path)
    _open_wal_db(live, *(f"row {i} {'x' * 200}" for i in range(500))).close()
    backup = tmp_path / "backups" / "db1" / service.create_backup("db1")["filename"]
    data = backup.read_bytes()
    backup.write_bytes(b"" if damage == "empty" else data[: len(data) // 2])
    before = _rows(live)

    with pytest.raises(OperationError, match="Invalid backup file"):
        service.restore_backup("db1", backup.name)

    assert _rows(live) == before
    assert not _safety_copies(tmp_path)


def test_restore_checks_the_disk_before_it_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Room for the safety copy and the restored content, or nothing is touched."""
    service = BackupService(str(tmp_path))
    _open_wal_db(_live(tmp_path), "pre-backup").close()
    created = service.create_backup("db1")
    monkeypatch.setattr(
        "chaoscypher_core.utils.disk.shutil.disk_usage", lambda _path: SimpleNamespace(free=0)
    )

    with pytest.raises(InsufficientStorageError):
        service.restore_backup("db1", created["filename"])

    assert not _safety_copies(tmp_path)


def test_backup_counts_the_wal_in_the_space_it_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Commits still in the WAL end up in the backup, so they need room too."""
    from chaoscypher_core.services import backup as backup_module

    needed: list[int] = []
    monkeypatch.setattr(
        backup_module, "check_disk_space", lambda _path, min_bytes: needed.append(min_bytes)
    )
    live = _live(tmp_path)
    holder = _open_wal_db(live, *("x" * 500 for _ in range(2000)))
    try:
        wal = live.with_name("app.db-wal").stat().st_size
        BackupService(str(tmp_path)).create_backup("db1")
    finally:
        holder.close()

    assert wal > 500_000
    assert needed[0] >= wal + 100 * 1024 * 1024


@pytest.mark.parametrize("source", ["missing", "empty", "no tables"])
def test_a_backup_with_nothing_in_it_never_wipes_the_database(tmp_path: Path, source: str) -> None:
    """``connect`` creates a missing file, and an empty one is a valid database."""
    live, backup = tmp_path / "app.db", tmp_path / "backup.db"
    _open_wal_db(live, "live").close()
    if source == "empty":
        backup.write_bytes(b"")
    elif source == "no tables":
        with contextlib.closing(sqlite3.connect(str(backup))) as conn:
            conn.execute("PRAGMA user_version=3")

    with pytest.raises(OperationError, match="Invalid backup file"):
        restore_database(backup, live)

    assert _rows(live) == {"live"}
    assert backup.exists() is (source != "missing")


def test_a_backup_deleted_during_the_safety_copy_is_still_restored(tmp_path: Path) -> None:
    """The file that was checked is the one copied, whatever happens to its name."""
    live, backup = tmp_path / "app.db", tmp_path / "backup.db"
    _open_wal_db(backup, "backup").close()
    _open_wal_db(live, "live").close()

    restore_database(backup, live, before_write=backup.unlink)

    assert _rows(live) == {"backup"}


def test_the_newest_three_safety_copies_are_kept(tmp_path: Path) -> None:
    """A second restore used to overwrite the copy of what the first one replaced."""
    service = BackupService(str(tmp_path))
    _open_wal_db(_live(tmp_path), "backup").close()
    created = service.create_backup("db1")

    def _restore_over(row: str) -> None:
        with contextlib.closing(sqlite3.connect(str(_live(tmp_path)))) as conn:
            conn.execute("DELETE FROM t")
            conn.execute("INSERT INTO t VALUES (?)", (row,))
            conn.commit()
        service.restore_backup("db1", created["filename"])

    _restore_over("original")
    _restore_over("second")
    assert [_rows(p) for p in _safety_copies(tmp_path)] == [{"original"}, {"second"}]
    _restore_over("third")
    _restore_over("fourth")
    assert [_rows(p) for p in _safety_copies(tmp_path)] == [{"second"}, {"third"}, {"fourth"}]


def test_restores_that_fail_never_push_out_an_older_safety_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing was replaced, so a copy of what is still there is worth nothing."""
    service = BackupService(str(tmp_path))
    _open_wal_db(_live(tmp_path), "original").close()
    created = service.create_backup("db1")
    service.restore_backup("db1", created["filename"])

    def _busy(*_args: object) -> None:
        raise OperationError("The database is busy", operation="backup_restore")

    monkeypatch.setattr("chaoscypher_core.database.backup._copy_into_live", _busy)
    for _ in range(5):
        with pytest.raises(OperationError, match="busy"):
            service.restore_backup("db1", created["filename"])

    assert [_rows(path) for path in _safety_copies(tmp_path)] == [{"original"}]


def test_a_killed_restores_partial_copy_is_removed_by_the_next(tmp_path: Path) -> None:
    """A kill during the safety copy leaves a file as large as the database."""
    service = BackupService(str(tmp_path))
    live = _live(tmp_path)
    _open_wal_db(live, "live").close()
    created = service.create_backup("db1")
    killed = live.with_name("app.db.pre_restore_20260101_000000_000000.partial")
    for path in (killed, killed.with_name(f"{killed.name}-journal")):
        path.write_bytes(b"half a copy")

    service.restore_backup("db1", created["filename"])

    assert [_rows(path) for path in _safety_copies(tmp_path)] == [{"live"}]


def test_an_unreadable_copy_never_takes_the_place_of_a_good_one(tmp_path: Path) -> None:
    """Restoring over damaged files again and again keeps the last good state."""
    service = BackupService(str(tmp_path))
    live = _live(tmp_path)
    _open_wal_db(live, "good").close()
    created = service.create_backup("db1")
    service.restore_backup("db1", created["filename"])
    for _ in range(4):
        live.write_bytes(b"not a database any more" * 500)
        service.restore_backup("db1", created["filename"])

    assert [_rows(p) for p in _safety_copies(tmp_path)] == [{"good"}]
    assert len(_safety_copies(tmp_path, "unreadable")) == 3


def test_deleting_a_backup_waits_for_the_restore(tmp_path: Path) -> None:
    """Delete, retention and backups take the lock a restore holds, per database."""
    service = BackupService(str(tmp_path))
    _open_wal_db(_live(tmp_path), "live").close()
    created = service.create_backup("db1")
    backup = service.get_backup_path("db1", created["filename"])
    seen: list[bool] = []
    deleting = threading.Thread(target=service.delete_backup, args=("db1", backup.name))

    def _delete_meanwhile() -> None:
        deleting.start()
        deleting.join(timeout=0.2)
        seen.append(backup.exists())

    restore_database(backup, _live(tmp_path), before_write=_delete_meanwhile)
    deleting.join(timeout=30)

    assert seen == [True]
    assert not backup.exists()


def test_a_backup_of_a_deleted_database_can_be_deleted(tmp_path: Path) -> None:
    """Taking the lock must not make the database's folder again."""
    service = BackupService(str(tmp_path))
    _open_wal_db(_live(tmp_path), "live").close()
    created = service.create_backup("db1")
    shutil.rmtree(_live(tmp_path).parent)

    service.delete_backup("db1", created["filename"])

    assert service.list_backups("db1") == []
    assert not _live(tmp_path).parent.exists()


def test_a_restore_leaves_no_large_wal(tmp_path: Path) -> None:
    """The copy goes through the WAL; a reader that finishes soon does not make it stay."""
    live, backup = tmp_path / "app.db", tmp_path / "backup.db"
    _open_wal_db(backup, *("x" * 1000 for _ in range(3000))).close()
    _open_wal_db(live, "live").close()
    reader = sqlite3.connect(str(live), check_same_thread=False)
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM t").fetchall()
    done = threading.Timer(0.5, reader.rollback)

    try:
        restore_database(backup, live, before_write=done.start)
        assert live.with_name("app.db-wal").stat().st_size == 0
    finally:
        done.join()
        reader.close()


def test_the_file_put_in_place_is_flushed_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rename that reaches the disk before the content would leave an empty database."""
    from chaoscypher_core.database import backup as backup_module

    live, backup = tmp_path / "app.db", tmp_path / "backup.db"
    _open_wal_db(backup, "backup").close()
    live.write_bytes(b"not a database any more" * 500)
    flushed: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        backup_module,
        "_flush_to_disk",
        lambda path: flushed.append((path.name, live.read_bytes().startswith(b"not a"))),
    )

    restore_database(backup, live)

    assert flushed == [("app.db.restoring", True), (tmp_path.name, False)]
