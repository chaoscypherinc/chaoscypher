# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Database backup and restore service."""

import contextlib
import re
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from chaoscypher_core.database.backup import (
    connect_read_only,
    count_tables,
    database_copies_lock,
    is_unreadable_database,
    restore_database,
    vacuum_into,
)
from chaoscypher_core.database.migrations.startup import restoring
from chaoscypher_core.exceptions import NotFoundError, OperationError, ValidationError
from chaoscypher_core.utils.database_name import is_valid_database_name
from chaoscypher_core.utils.disk import DEFAULT_MIN_BYTES, check_disk_space


logger = structlog.get_logger(__name__)

# A backup file is ``app_<UTC timestamp>.db``; the scheduler reads the newest
# one's stamp back as the last run, so both sides share this format.
_BACKUP_TIMESTAMP_FORMAT = "%Y%m%d_%H%M%S"

# Any other name in the folder is a file somebody put there: not listed, not
# counted and never deleted.
_BACKUP_NAME = re.compile(r"app_\d{8}_\d{6}\.db")

# Beside a backup the schedule made: ``<backup>.scheduled``, an empty file. A backup
# without one was made by a person (or before the schedule marked its own), and the
# schedule neither counts nor deletes it.
_SCHEDULED_MARK = ".scheduled"

# Copies of what a restore replaced, beside the database.
_SAFETY_COPY = ".pre_restore_"
_UNREADABLE_COPY = ".unreadable_"
_SAFETY_TIMESTAMP_FORMAT = "%Y%m%d_%H%M%S_%f"
_SAFETY_COPIES_KEPT = 3


def _size_on_disk(db_path: Path) -> int:
    """Bytes a full copy may need: the file and the commits still in its WAL, 0 when missing."""
    wal = db_path.with_name(f"{db_path.name}-wal")
    return sum(path.stat().st_size for path in (db_path, wal) if path.exists())


def _backup_filename(taken: datetime) -> str:
    """The name of a backup taken at ``taken``."""
    return f"app_{taken.strftime(_BACKUP_TIMESTAMP_FORMAT)}.db"


def _mark_of(backup_path: Path) -> Path:
    """Where the mark of a scheduled backup is (see ``_SCHEDULED_MARK``)."""
    return backup_path.with_name(f"{backup_path.name}{_SCHEDULED_MARK}")


def _write_copy(db_path: Path, target: Path, *, with_tables: bool = False) -> None:
    """Write a clean copy of ``db_path``, its WAL included, to ``target``; whole or not at all.

    VACUUM INTO writes a side file that is then renamed: an erroring or killed
    VACUUM leaves its (empty or rolled-back) target behind, and under the final
    name it would list as the newest backup and evict a good one from retention.

    Args:
        db_path: The database to copy.
        target: Where the copy goes.
        with_tables: Refuse a database with no tables. Its copy would only take
            the place of a good backup.

    """
    partial = target.with_name(f"{target.name}.partial")
    partial.unlink(missing_ok=True)  # VACUUM INTO refuses to overwrite
    conn = sqlite3.connect(str(db_path))
    try:
        vacuum_into(conn, partial)
        if with_tables:
            with contextlib.closing(sqlite3.connect(str(partial))) as copy:
                tables = count_tables(copy)
            if not tables:
                msg = "The database has no tables, so there is nothing to back up."
                raise OperationError(msg, operation="backup_create")
    except BaseException:
        conn.close()
        for leftover in (partial, partial.with_name(f"{partial.name}-journal")):
            leftover.unlink(missing_ok=True)
        raise
    conn.close()
    partial.replace(target)


def _write_safety_copy(db_path: Path) -> Path:
    """Copy the current state to ``app.db.pre_restore_<UTC timestamp>``.

    A database SQLite cannot read is what a restore is for, so it is copied as
    the bytes it is instead of refusing, under a name of its own
    (``app.db.unreadable_<UTC timestamp>``): it is never counted against, or
    written over, a copy that can be read.

    Runs under the lock of the database's copies, so a partial copy found here is
    what a killed restore left behind, and goes first.
    """
    for leftover in db_path.parent.glob(f"{db_path.name}{_SAFETY_COPY}*.partial*"):
        leftover.unlink(missing_ok=True)
    stamp = datetime.now(UTC).strftime(_SAFETY_TIMESTAMP_FORMAT)
    safety = db_path.with_name(f"{db_path.name}{_SAFETY_COPY}{stamp}")
    try:
        # Read-only first: closing a normal connection to an unreadable file
        # deletes its WAL, which belongs in the copy.
        with contextlib.closing(connect_read_only(db_path)) as conn:
            count_tables(conn)
        _write_copy(db_path, safety)
    except sqlite3.DatabaseError as exc:
        if not is_unreadable_database(exc):
            raise
        safety = db_path.with_name(f"{db_path.name}{_UNREADABLE_COPY}{stamp}")
        shutil.copy2(db_path, safety)
        wal = db_path.with_name(f"{db_path.name}-wal")
        if wal.exists():
            shutil.copy2(wal, safety.with_name(f"{safety.name}-wal"))
        logger.warning("safety_backup_of_unreadable_database", error=str(exc))
    logger.info("safety_backup_created", path=str(safety))
    return safety


def _prune_safety_copies(db_path: Path) -> None:
    """Keep the newest safety copies of each kind; best effort, after every restore, done or not."""
    for kind in (_SAFETY_COPY, _UNREADABLE_COPY):
        copies = sorted(
            path
            for path in db_path.parent.glob(f"{db_path.name}{kind}*")
            if not path.name.endswith(("-wal", "-shm", "-journal", ".partial"))
        )
        for old in copies[:-_SAFETY_COPIES_KEPT]:
            try:
                for path in (old, *(old.with_name(f"{old.name}{s}") for s in ("-wal", "-shm"))):
                    path.unlink(missing_ok=True)
            except OSError:
                logger.warning("safety_backup_prune_failed", path=str(old), exc_info=True)


class BackupService:
    """Manages SQLite database backups and restores."""

    def __init__(self, data_dir: str, backup_subdir: str = "backups") -> None:
        """Initialize backup service.

        Args:
            data_dir: Root data directory containing databases/
            backup_subdir: Subdirectory name for backups under data_dir

        """
        self._data_dir = Path(data_dir)
        self._backup_dir = self._data_dir / backup_subdir

    @staticmethod
    def _validate_database_name(database_name: str) -> None:
        """Refuse a name no database can have, before it becomes part of a path.

        Args:
            database_name: Name to validate.

        Raises:
            ValidationError: If the name contains unsafe characters.

        """
        if not is_valid_database_name(database_name):
            msg = f"Invalid database name: {database_name!r}"
            raise ValidationError(msg, field="database_name")

    def _db_path(self, database_name: str) -> Path:
        """Where the named database is."""
        return self._data_dir / "databases" / database_name / "app.db"

    def create_backup(self, database_name: str, *, scheduled: bool = False) -> dict[str, Any]:
        """Create a backup of the specified database using VACUUM INTO.

        VACUUM INTO creates a clean, compacted copy without blocking writers.

        Args:
            database_name: Name of the database to back up.
            scheduled: Mark it as the schedule's own, which may delete it again.

        Returns:
            Dict with backup metadata (database, filename, size, created_at, scheduled).

        Raises:
            ValidationError: If ``database_name`` contains unsafe characters
                or the resolved backup path escapes the expected directory.
            NotFoundError: If the database does not exist.
            OperationError: If the database has no tables.

        """
        self._validate_database_name(database_name)
        db_path = self._db_path(database_name)
        if not db_path.exists():
            raise NotFoundError("Database", database_name)

        backup_dir = self._backup_dir / database_name
        backup_dir.mkdir(parents=True, exist_ok=True)

        # Room for the copy, plus headroom.
        check_disk_space(backup_dir, min_bytes=_size_on_disk(db_path) + DEFAULT_MIN_BYTES)

        with database_copies_lock(db_path):
            taken = datetime.now(UTC)
            # Two in one second: the second must not take the first one's name.
            while (backup_dir / _backup_filename(taken)).exists():
                taken += timedelta(seconds=1)
            timestamp = taken.strftime(_BACKUP_TIMESTAMP_FORMAT)
            backup_filename = _backup_filename(taken)
            backup_path = backup_dir / backup_filename

            # Validate the resolved path stays within the expected backup directory
            resolved = backup_path.resolve()
            if not resolved.is_relative_to(backup_dir.resolve()):
                raise ValidationError("Invalid backup path", field="backup_path")

            _write_copy(db_path, resolved, with_tables=True)
            if scheduled:
                # After the backup: cut short in between, it is kept, not pruned.
                _mark_of(backup_path).touch()

        size = backup_path.stat().st_size
        logger.info(
            "backup_created",
            database=database_name,
            file=backup_filename,
            size_bytes=size,
            scheduled=scheduled,
        )

        return {
            "database": database_name,
            "filename": backup_filename,
            "size": size,
            "created_at": timestamp,
            "scheduled": scheduled,
        }

    def list_backups(self, database_name: str) -> list[dict[str, Any]]:
        """List available backups for a database, newest first.

        Args:
            database_name: Name of the database.

        Returns:
            List of dicts with backup metadata (database, filename, size, created_at,
            scheduled).

        """
        self._validate_database_name(database_name)
        backup_dir = self._backup_dir / database_name
        if not backup_dir.exists():
            return []

        return [
            {
                "database": database_name,
                "filename": f.name,
                "size": f.stat().st_size,
                "created_at": f.stem.replace("app_", ""),
                "scheduled": _mark_of(f).exists(),
            }
            for f in sorted(backup_dir.glob("app_*.db"), reverse=True)
            if _BACKUP_NAME.fullmatch(f.name)
        ]

    def seconds_until_due(
        self, database_name: str, interval_seconds: int, now: datetime | None = None
    ) -> float:
        """Seconds until the next scheduled backup of ``database_name`` is due.

        The last run is the filename stamp of the newest backup the schedule made,
        so the schedule survives restarts: ``0.0`` when it made none or the newest
        is at least ``interval_seconds`` old, else the remainder. A backup a person
        made does not put it off.

        Args:
            database_name: Name of the database.
            interval_seconds: The schedule's interval.
            now: The current time (tests pass a fixed clock).

        """
        current = now or datetime.now(UTC)
        for backup in self.list_backups(database_name):
            if not backup["scheduled"]:
                continue
            try:
                last = datetime.strptime(backup["created_at"], _BACKUP_TIMESTAMP_FORMAT).replace(
                    tzinfo=UTC
                )
            except ValueError:
                continue
            due = last + timedelta(seconds=interval_seconds)
            return max(0.0, (due - current).total_seconds())
        return 0.0

    def run_scheduled(
        self, database_name: str, interval_seconds: int, retention_count: int
    ) -> float:
        """Back one database up if its schedule says so, and prune its old backups.

        The schedule, the free space and the retention count are each this
        database's own, so a caller going through every database can let one
        fail and go on with the next. Old backups are pruned only after a new
        one is complete: a database whose backups fail, or which has no tables
        any more, keeps what it has.

        Args:
            database_name: Name of the database.
            interval_seconds: The schedule's interval.
            retention_count: Number of this database's scheduled backups to keep.

        Returns:
            Seconds until its next backup is due.

        """
        due_in = self.seconds_until_due(database_name, interval_seconds)
        if due_in > 0:
            return due_in
        result = self.create_backup(database_name, scheduled=True)
        removed = self.cleanup_old_backups(database_name, retention_count)
        logger.info("scheduled_backup_completed", removed_old=removed, **result)
        return float(interval_seconds)

    def restore_backup(self, database_name: str, backup_filename: str) -> dict[str, str | None]:
        """Restore a database from a backup file: whole, or not at all.

        The current state is first copied beside the database, as
        ``app.db.pre_restore_<UTC timestamp>``; the newest three of those copies are
        kept, so restoring twice does not lose the original. The restore itself is one
        SQLite transaction
        (:func:`~chaoscypher_core.database.backup.restore_database`), so a
        failure at any point leaves the database as it was. A backup from before a
        schema upgrade leaves the database blocked until the older version runs or a
        person applies the upgrade
        (:func:`~chaoscypher_core.database.migrations.startup.restoring`).

        Args:
            database_name: Name of the database to restore.
            backup_filename: Filename of the backup to restore from.

        Returns:
            Dict with restore metadata (database, restored_from, and
            safety_copy: the filename of the copy of the previous state, None
            when there was no database to copy).

        Raises:
            ValidationError: If the resolved backup path escapes the expected
                directory.
            NotFoundError: If the backup file does not exist.
            OperationError: If the backup file is damaged or has no tables, or the
                database stayed locked by another writer.
            InsufficientStorageError: If the disk cannot hold the safety copy
                and the restore.

        """
        self._validate_database_name(database_name)
        backup_path = self._backup_dir / database_name / backup_filename
        resolved = backup_path.resolve()
        if not resolved.is_relative_to((self._backup_dir / database_name).resolve()):
            raise ValidationError("Invalid backup path", field="backup_path")
        if not backup_path.exists():
            raise NotFoundError("Backup", backup_filename)

        db_path = self._db_path(database_name)
        safety: Path | None = None
        changed = False

        def _note_change() -> None:
            nonlocal changed
            changed = True

        def _keep_current_state() -> None:
            nonlocal safety
            # The safety copy, then the restored content: once in the WAL, once in
            # the file where that has to grow.
            live_size, backup_size = _size_on_disk(db_path), backup_path.stat().st_size
            growth = max(0, backup_size - live_size)
            check_disk_space(
                db_path.parent,
                min_bytes=live_size + backup_size + growth + DEFAULT_MIN_BYTES,
            )
            if db_path.exists():
                safety = _write_safety_copy(db_path)

        with restoring(db_path):
            try:
                restore_database(
                    backup_path,
                    db_path,
                    before_write=_keep_current_state,
                    on_change=_note_change,
                )
            except Exception:  # not Ctrl-C, which can land between the copy and its note
                # A copy of what is still there would only push an older one out.
                if safety is not None and not changed:
                    safety.unlink(missing_ok=True)
                raise
            finally:
                _prune_safety_copies(db_path)

        logger.info(
            "backup_restored",
            database=database_name,
            from_file=backup_filename,
        )
        return {
            "database": database_name,
            "restored_from": backup_filename,
            "safety_copy": safety.name if safety is not None else None,
        }

    def delete_backup(self, database_name: str, backup_filename: str) -> None:
        """Delete a specific backup file.

        Args:
            database_name: Name of the database.
            backup_filename: Filename of the backup to delete.

        Raises:
            ValidationError: If the backup path is outside the expected directory.
            NotFoundError: If the backup file does not exist.

        """
        self._validate_database_name(database_name)
        backup_path = self._backup_dir / database_name / backup_filename
        resolved = backup_path.resolve()
        if not resolved.is_relative_to((self._backup_dir / database_name).resolve()):
            raise ValidationError("Invalid backup path", field="backup_path")
        if not backup_path.exists():
            raise NotFoundError("Backup", backup_filename)
        with database_copies_lock(self._db_path(database_name)):
            backup_path.unlink(missing_ok=True)
            _mark_of(backup_path).unlink(missing_ok=True)
        logger.info("backup_deleted", database=database_name, file=backup_filename)

    def cleanup_old_backups(self, database_name: str, retention_count: int) -> int:
        """Remove the schedule's own old backups exceeding retention count.

        A backup a person made is neither counted nor removed.

        Args:
            database_name: Name of the database.
            retention_count: Number of scheduled backups to retain.

        Returns:
            Number of backups removed.

        """
        self._validate_database_name(database_name)
        for mark in (self._backup_dir / database_name).glob(f"app_*.db{_SCHEDULED_MARK}"):
            if not mark.with_name(mark.name.removesuffix(_SCHEDULED_MARK)).exists():
                mark.unlink(missing_ok=True)
        scheduled = [b for b in self.list_backups(database_name) if b["scheduled"]]
        to_remove = scheduled[retention_count:]
        for backup in to_remove:
            self.delete_backup(database_name, backup["filename"])
        return len(to_remove)

    def get_backup_path(self, database_name: str, backup_filename: str) -> Path:
        """Get the full path to a backup file for download.

        Args:
            database_name: Name of the database.
            backup_filename: Filename of the backup.

        Returns:
            Full path to the backup file.

        Raises:
            ValidationError: If the backup path is outside the expected directory.
            NotFoundError: If the backup file does not exist.

        """
        self._validate_database_name(database_name)
        path = self._backup_dir / database_name / backup_filename
        resolved = path.resolve()
        if not resolved.is_relative_to((self._backup_dir / database_name).resolve()):
            raise ValidationError("Invalid backup path", field="backup_path")
        if not path.exists():
            raise NotFoundError("Backup", backup_filename)
        return path
