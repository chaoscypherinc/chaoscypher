# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The backup schedule is read from the backups on disk, one database at a time."""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chaoscypher_core.exceptions import NotFoundError, OperationError
from chaoscypher_core.services.backup import BackupService


DAY = 86_400
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


def _scheduled(folder: Path, *stamps: str) -> None:
    """Backups the schedule made, marked as its own."""
    folder.mkdir(parents=True, exist_ok=True)
    for stamp in stamps:
        (folder / f"app_{stamp}.db").write_bytes(b"")
        (folder / f"app_{stamp}.db.scheduled").touch()


def _service_with(tmp_path: Path, *stamps: str) -> BackupService:
    _scheduled(tmp_path / "backups" / "default", *stamps)
    return BackupService(data_dir=str(tmp_path))


def test_due_now_when_no_backup_exists(tmp_path: Path) -> None:
    assert _service_with(tmp_path).seconds_until_due("default", DAY, now=NOW) == 0.0


def test_waits_only_the_remainder_after_a_recent_backup(tmp_path: Path) -> None:
    """A restart two hours after the last backup waits 22 hours, not a full day."""
    service = _service_with(tmp_path, "20261130_120000", "20261201_100000")
    assert service.seconds_until_due("default", DAY, now=NOW) == 22 * 3600


def test_due_now_when_the_newest_backup_is_older_than_the_interval(tmp_path: Path) -> None:
    service = _service_with(tmp_path, "20261129_090000")
    assert service.seconds_until_due("default", DAY, now=NOW) == 0.0


def test_skips_a_backup_whose_name_carries_no_timestamp(tmp_path: Path) -> None:
    service = _service_with(tmp_path, "zz_manual", "20261201_100000")
    assert service.seconds_until_due("default", DAY, now=NOW) == 22 * 3600


def _seed(tmp_path: Path, name: str) -> None:
    folder = tmp_path / "databases" / name
    folder.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(str(folder / "app.db"))) as conn:
        conn.execute("CREATE TABLE t (id INTEGER)")
        conn.commit()


def test_scheduled_run_backs_up_and_prunes_that_database_only(tmp_path: Path) -> None:
    """Retention is per database: a run of one never touches another's backups."""
    service = BackupService(data_dir=str(tmp_path))
    for name in ("one", "two"):
        _seed(tmp_path, name)
        _scheduled(tmp_path / "backups" / name, *(f"2026010{day}_000000" for day in (1, 2, 3)))

    assert service.run_scheduled("one", interval_seconds=3600, retention_count=2) == 3600.0

    kept = [b["filename"] for b in service.list_backups("one")]
    assert len(kept) == 2
    assert kept[1] == "app_20260103_000000.db"
    assert len(service.list_backups("two")) == 3


def test_scheduled_run_that_is_not_due_does_nothing(tmp_path: Path) -> None:
    """A recent backup: only the time until the next one comes back."""
    _seed(tmp_path, "one")
    service = BackupService(data_dir=str(tmp_path))
    created = service.create_backup("one", scheduled=True)

    assert 0 < service.run_scheduled("one", interval_seconds=3600, retention_count=1) <= 3600

    assert [b["filename"] for b in service.list_backups("one")] == [created["filename"]]


def test_failed_scheduled_run_prunes_nothing(tmp_path: Path) -> None:
    """A database whose backups fail keeps the ones it has."""
    _scheduled(tmp_path / "backups" / "gone", *(f"2026010{day}_000000" for day in (1, 2, 3)))
    service = BackupService(data_dir=str(tmp_path))

    with pytest.raises(NotFoundError):
        service.run_scheduled("gone", interval_seconds=3600, retention_count=1)

    assert len(service.list_backups("gone")) == 3


def test_every_name_a_database_can_have_can_be_backed_up(tmp_path: Path) -> None:
    """An ASCII-only check refused backups of a database the app had created."""
    name = "研究ノート"
    _seed(tmp_path, name)
    service = BackupService(data_dir=str(tmp_path))

    created = service.create_backup(name)

    assert service.list_backups(name)[0]["database"] == name
    assert service.restore_backup(name, created["filename"])["database"] == name


def test_a_database_without_tables_costs_no_backup(tmp_path: Path) -> None:
    """Its copy would push the last good backup out, one run after the other."""
    folder = tmp_path / "backups" / "one"
    _scheduled(folder, "20260101_000000")
    live = tmp_path / "databases" / "one" / "app.db"
    live.parent.mkdir(parents=True)
    live.write_bytes(b"")
    service = BackupService(data_dir=str(tmp_path))

    for _ in range(3):
        with pytest.raises(OperationError, match="no tables"):
            service.run_scheduled("one", interval_seconds=3600, retention_count=1)

    assert sorted(path.name for path in folder.iterdir()) == [
        "app_20260101_000000.db",
        "app_20260101_000000.db.scheduled",
    ]


def test_the_schedule_neither_counts_nor_deletes_what_a_person_made(tmp_path: Path) -> None:
    """Backups made through the API, and files somebody named or copied there."""
    _seed(tmp_path, "one")
    folder = tmp_path / "backups" / "one"
    _scheduled(folder, "20260101_000000", "20260102_000000")
    by_hand = [
        "app_before-the-big-import.db",
        "app_20260103_000000 (copy).db",
        "app_20250101_000000.db",
    ]
    for name in by_hand:
        (folder / name).write_bytes(b"")
    service = BackupService(data_dir=str(tmp_path))
    mine = service.create_backup("one")

    # A minute-old backup of a person does not put the schedule off either.
    assert service.run_scheduled("one", interval_seconds=3600, retention_count=2) == 3600.0

    names = {path.name for path in folder.glob("*.db")}
    assert {*by_hand, mine["filename"], "app_20260102_000000.db"} < names
    assert "app_20260101_000000.db" not in names
    listed = {b["filename"]: b["scheduled"] for b in service.list_backups("one")}
    assert listed.pop(mine["filename"]) is False
    assert listed.pop("app_20250101_000000.db") is False
    assert len(listed) == 2
    assert all(listed.values())


def test_a_mark_goes_with_its_backup(tmp_path: Path) -> None:
    """Deleted here or by hand, a backup leaves no mark behind."""
    folder = tmp_path / "backups" / "one"
    _scheduled(folder, "20260101_000000", "20260102_000000")
    service = BackupService(data_dir=str(tmp_path))

    service.delete_backup("one", "app_20260101_000000.db")
    (folder / "app_20260102_000000.db").unlink()
    service.cleanup_old_backups("one", 1)

    assert list(folder.iterdir()) == []


def test_two_backups_in_one_second_are_two_files(tmp_path: Path) -> None:
    """The second one used to take the place of the first."""
    _seed(tmp_path, "one")
    service = BackupService(data_dir=str(tmp_path))

    names = {service.create_backup("one")["filename"] for _ in range(3)}

    assert len(names) == len(service.list_backups("one")) == 3
