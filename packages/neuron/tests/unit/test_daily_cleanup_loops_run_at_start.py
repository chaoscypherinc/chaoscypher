# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The daily orphan cleanups run their first pass at start, not a full interval later.

A worker restarted more often than the 24 h interval (a machine shut down
nightly) would otherwise never run them.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import pytest

from chaoscypher_neuron.worker import _orphan_files_cleanup_loop, _orphan_task_cleanup_loop


class _Adapter:
    def __init__(self) -> None:
        self.passes = 0

    @contextlib.contextmanager
    def thread_session_scope(self):  # type: ignore[no-untyped-def]
        yield None

    def cleanup_orphaned_chunk_tasks(self, *, older_than_seconds: int) -> int:
        self.passes += 1
        return 0


async def _passes_before_first_sleep(loop: Any, adapter: _Adapter) -> int:
    async def cancelled_sleep(seconds: float) -> None:
        raise asyncio.CancelledError

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("chaoscypher_neuron.worker.asyncio.sleep", cancelled_sleep)
        await loop
    return adapter.passes


@pytest.mark.asyncio
async def test_orphan_task_cleanup_runs_before_its_first_sleep() -> None:
    adapter = _Adapter()
    loop = _orphan_task_cleanup_loop(
        adapter=adapter, retention_days=7, interval_seconds=86400, pass_timeout_seconds=60
    )
    assert await _passes_before_first_sleep(loop, adapter) == 1


@pytest.mark.asyncio
async def test_orphan_files_cleanup_runs_before_its_first_sleep(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    adapter = _Adapter()

    def sweep(**_: Any) -> int:
        adapter.passes += 1
        return 0

    monkeypatch.setattr(
        "chaoscypher_core.services.sources.orphan_files.cleanup_orphan_source_files", sweep
    )
    loop = _orphan_files_cleanup_loop(
        adapter=adapter,
        staging_dir=tmp_path,
        data_dir=tmp_path,
        database_name="default",
        retention_days=1,
        interval_seconds=86400,
        pass_timeout_seconds=60,
    )
    assert await _passes_before_first_sleep(loop, adapter) == 1
