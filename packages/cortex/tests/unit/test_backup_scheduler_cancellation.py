# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``_backup_scheduler``: the schedule survives restarts and failed cycles, and a cancel logs and re-raises."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from structlog.testing import capture_logs

from chaoscypher_core import policy
from chaoscypher_cortex.lifespan import _backup_scheduler


def _settings(tmp_path: Path, *, enabled: bool) -> MagicMock:
    settings = MagicMock()
    settings.paths.data_dir = str(tmp_path)
    settings.data_dir = str(tmp_path)
    settings.backup.interval = "daily"
    settings.backup.enabled = enabled
    settings.backup.backup_dir = "backups"
    settings.backup.retention_count = 7
    settings.current_database = "default"
    db_path = tmp_path / "databases" / "default" / "app.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _a_database(db_path)
    return settings


def _a_database(path: Path) -> None:
    """A database with a table in it: one with none is not backed up."""
    with contextlib.closing(sqlite3.connect(str(path))) as conn, conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")


def _a_scheduled_backup(folder: Path, *, age: timedelta) -> str:
    """A backup the schedule made ``age`` ago: the file and its mark."""
    folder.mkdir(parents=True)
    name = f"app_{(datetime.now(UTC) - age).strftime('%Y%m%d_%H%M%S')}.db"
    (folder / name).write_bytes(b"")
    (folder / f"{name}.scheduled").touch()
    return name


async def _run_until_first_sleep(settings: MagicMock) -> list[float]:
    """Run the scheduler with real settings swapped for ``settings``; cancel at its first sleep."""
    sleeps: list[float] = []

    async def cancelled_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        raise asyncio.CancelledError

    with (
        patch("chaoscypher_core.app_config.get_settings", return_value=settings),
        patch("chaoscypher_cortex.lifespan.asyncio.sleep", new=cancelled_sleep),
    ):
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(_backup_scheduler(settings))
    return sleeps


@pytest.mark.asyncio
async def test_overdue_install_backs_up_at_startup(tmp_path: Path) -> None:
    """No backup on disk: the first one is made before any sleep, not a full interval later."""
    settings = _settings(tmp_path, enabled=True)

    await _run_until_first_sleep(settings)

    assert list((tmp_path / "backups" / "default").glob("app_*.db"))


@pytest.mark.asyncio
async def test_restart_after_a_recent_backup_waits_only_the_remainder(tmp_path: Path) -> None:
    """A backup made an hour before the restart: no new backup, and the wait is under a day."""
    settings = _settings(tmp_path, enabled=True)
    folder = tmp_path / "backups" / "default"
    name = _a_scheduled_backup(folder, age=timedelta(hours=1))

    sleeps = await _run_until_first_sleep(settings)

    assert [p.name for p in folder.glob("app_*.db")] == [name]
    assert sleeps and sleeps[0] <= 3600


@pytest.mark.asyncio
async def test_backup_scheduler_cancelled_during_sleep_logs_and_reraises(tmp_path: Path) -> None:
    """A cancel during the per-iteration sleep must log + re-raise."""
    settings = _settings(tmp_path, enabled=False)

    with capture_logs() as captured:
        await _run_until_first_sleep(settings)

    events = [c.get("event") for c in captured]
    assert "backup_scheduler_cancelled" in events, events


@pytest.mark.asyncio
async def test_settings_read_failure_costs_one_cycle_not_the_scheduler(tmp_path: Path) -> None:
    """A cycle whose settings read raises logs, waits the check interval, and backs up next cycle."""
    settings = _settings(tmp_path, enabled=True)
    sleeps: list[float] = []

    async def sleep_then_cancel_on_second(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    get_settings = MagicMock(side_effect=[RuntimeError("settings read failed"), settings])
    with (
        capture_logs() as captured,
        patch("chaoscypher_core.app_config.get_settings", new=get_settings),
        patch("chaoscypher_cortex.lifespan.asyncio.sleep", new=sleep_then_cancel_on_second),
    ):
        with pytest.raises(asyncio.CancelledError):
            await asyncio.create_task(_backup_scheduler(settings))

    events = [c.get("event") for c in captured]
    assert "backup_scheduler_cycle_failed" in events, events
    assert "backup_scheduler_cancelled" in events, events
    assert get_settings.call_count == 2
    # The failed cycle waits the regular check interval: no spin, no stall.
    assert sleeps[0] == float(min(policy.BACKUP_INTERVAL_PRESETS.values()))
    # The next cycle ran normally and took the overdue backup.
    assert list((tmp_path / "backups" / "default").glob("app_*.db"))


@pytest.mark.asyncio
async def test_every_database_is_backed_up_when_one_fails(tmp_path: Path) -> None:
    """A database that cannot be backed up is named in the log; the ones after it still are."""
    settings = _settings(tmp_path, enabled=True)
    for name in ("broken", "zeta"):
        (tmp_path / "databases" / name).mkdir()
    (tmp_path / "databases" / "broken" / "app.db").write_bytes(b"not a database" * 100)
    _a_database(tmp_path / "databases" / "zeta" / "app.db")

    with capture_logs() as captured:
        sleeps = await _run_until_first_sleep(settings)

    made = {
        name: list((tmp_path / "backups" / name).glob("app_*.db")) for name in ("default", "zeta")
    }
    assert all(len(files) == 1 for files in made.values()), made
    assert not list((tmp_path / "backups" / "broken").glob("app_*.db"))
    failed = [c for c in captured if c.get("event") == "scheduled_backup_failed"]
    assert [c["database"] for c in failed] == ["broken"]
    # Tried again at the next check, not a whole interval later.
    assert sleeps == [float(min(policy.BACKUP_INTERVAL_PRESETS.values()))]


@pytest.mark.asyncio
async def test_the_next_check_is_when_the_first_database_is_due(tmp_path: Path) -> None:
    """Each database has its own clock; the scheduler wakes for the earliest."""
    settings = _settings(tmp_path, enabled=True)
    other = tmp_path / "databases" / "other"
    other.mkdir()
    _a_database(other / "app.db")
    folder = tmp_path / "backups" / "other"
    _a_scheduled_backup(folder, age=timedelta(hours=23, minutes=50))

    sleeps = await _run_until_first_sleep(settings)

    assert list((tmp_path / "backups" / "default").glob("app_*.db"))
    assert len(list(folder.glob("app_*.db"))) == 1
    assert 0 < sleeps[0] <= 600
