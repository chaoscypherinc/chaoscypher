# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Verify _orphan_files_cleanup_loop does not block the event loop.

Mirrors test_orphan_task_cleanup_async.py — the cleanup helper is sync
filesystem I/O, so the loop must drive it through asyncio.to_thread
to keep the event loop responsive.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from chaoscypher_core.testing.waiting import SlowSyncCall, until


@pytest.mark.asyncio
async def test_orphan_files_cleanup_does_not_block_event_loop(tmp_path: Path) -> None:
    """A slow synchronous filesystem sweep must not stall a concurrent task."""
    from chaoscypher_neuron.worker import _orphan_files_cleanup_loop

    adapter = MagicMock()
    slow_cleanup = SlowSyncCall(returns=0)  # a slow filesystem walk

    with patch(
        "chaoscypher_core.services.sources.orphan_files.cleanup_orphan_source_files",
        autospec=True,
        side_effect=slow_cleanup,
    ):
        cleanup_task = asyncio.create_task(
            _orphan_files_cleanup_loop(
                adapter=adapter,
                staging_dir=tmp_path,
                data_dir=tmp_path,
                database_name="default",
                retention_days=1,
                interval_seconds=0.01,
                pass_timeout_seconds=60,
            )
        )
        try:
            await until(slow_cleanup.entered.is_set)
            slow_cleanup.release.set()  # only a loop that still runs gets here in time
            await until(lambda: bool(slow_cleanup.released))
        finally:
            cleanup_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass

    assert slow_cleanup.released[0], "the event loop stood still during the cleanup"
