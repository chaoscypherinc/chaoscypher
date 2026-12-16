# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``_backup_scheduler``: the schedule survives restarts, and a cancel logs and re-raises."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from structlog.testing import capture_logs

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
    sqlite3.connect(str(db_path)).close()
    return settings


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
    folder.mkdir(parents=True)
    stamp = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y%m%d_%H%M%S")
    (folder / f"app_{stamp}.db").write_bytes(b"")

    sleeps = await _run_until_first_sleep(settings)

    assert [p.name for p in folder.glob("app_*.db")] == [f"app_{stamp}.db"]
    assert sleeps and sleeps[0] <= 3600


@pytest.mark.asyncio
async def test_backup_scheduler_cancelled_during_sleep_logs_and_reraises(tmp_path: Path) -> None:
    """A cancel during the per-iteration sleep must log + re-raise."""
    settings = _settings(tmp_path, enabled=False)

    with capture_logs() as captured:
        await _run_until_first_sleep(settings)

    events = [c.get("event") for c in captured]
    assert "backup_scheduler_cancelled" in events, events
