# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``BackupService.seconds_until_due`` reads the schedule from the backups on disk."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from chaoscypher_core.services.backup import BackupService


DAY = 86_400
NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)


def _service_with(tmp_path: Path, *stamps: str) -> BackupService:
    folder = tmp_path / "backups" / "default"
    folder.mkdir(parents=True)
    for stamp in stamps:
        (folder / f"app_{stamp}.db").write_bytes(b"")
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
