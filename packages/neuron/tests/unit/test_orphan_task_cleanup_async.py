# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Verify _orphan_task_cleanup_loop does not block the event loop."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from chaoscypher_core.testing.waiting import SlowSyncCall, until


@pytest.mark.asyncio
async def test_orphan_cleanup_does_not_block_event_loop() -> None:
    """A slow synchronous adapter call must not stall a concurrent task."""
    from chaoscypher_neuron.worker import _orphan_task_cleanup_loop

    adapter = MagicMock()
    slow_cleanup = SlowSyncCall(returns=0)  # a slow DELETE
    adapter.cleanup_orphaned_chunk_tasks.side_effect = slow_cleanup

    cleanup_task = asyncio.create_task(
        _orphan_task_cleanup_loop(
            adapter=adapter,
            retention_days=7,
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
