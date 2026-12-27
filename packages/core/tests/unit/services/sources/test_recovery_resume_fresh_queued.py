# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Resuming a source re-sends its waiting chunks at once, whatever their age.

A chunk task that ran while the source was paused is acknowledged without
moving its row off ``queued``. The automatic pass leaves a freshly queued row
alone for ``stalled_threshold_seconds``; the user's own resume went through the
same age check, so it answered "resumed" and sent nothing for ten minutes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest

from chaoscypher_core.services.sources.recovery import SourceRecovery


def _seed(adapter: Any, statuses: dict[str, str]) -> None:
    """An extracting source whose chunk rows all changed state just now."""
    adapter.create_source(
        {
            "id": "src-1",
            "database_name": adapter.database_name,
            "filename": "src-1.pdf",
            "filepath": "/tmp/src-1.pdf",
            "file_type": "pdf",
            "file_size": 100,
            "content_hash": "hash-src-1",
            "status": "extracting",
            "auto_analyze": True,
        }
    )
    adapter.create_extraction_job(job_id="job-1", source_id="src-1", database_name="default")
    adapter.update_extraction_job("job-1", {"status": "running", "total_chunks": len(statuses)})
    now = datetime.now(UTC)
    for index, (task_id, status) in enumerate(statuses.items()):
        adapter.create_chunk_task(
            task_id=task_id, job_id="job-1", database_name="default", chunk_index=index
        )
        adapter.update_chunk_task(task_id, {"status": status, "queued_at": now, "started_at": now})


def _recovery(adapter: Any, in_flight: set[str]) -> tuple[SourceRecovery, AsyncMock]:
    queue = AsyncMock()
    queue.enqueue = AsyncMock(return_value={"task_id": "t"})
    queue.task_exists_for_source = AsyncMock(return_value=False)
    queue.in_flight_chunk_task_ids = AsyncMock(return_value=in_flight)
    return (
        SourceRecovery(adapter=adapter, queue_client=queue, stalled_threshold_seconds=600),
        queue,
    )


@pytest.mark.asyncio
async def test_resume_sends_freshly_queued_chunks(in_memory_adapter: Any) -> None:
    _seed(in_memory_adapter, {"c1": "queued", "c2": "queued"})
    recovery, queue = _recovery(in_memory_adapter, set())
    assert await recovery.recover_source(source_id="src-1", database_name="default") is True
    assert queue.enqueue.await_count == 2


@pytest.mark.asyncio
async def test_resume_leaves_a_chunk_a_worker_just_took(in_memory_adapter: Any) -> None:
    """Only waiting rows skip the age check: a running one may be alive."""
    _seed(in_memory_adapter, {"c1": "queued", "c2": "running"})
    recovery, queue = _recovery(in_memory_adapter, set())
    await recovery.recover_source(source_id="src-1", database_name="default")
    assert queue.enqueue.await_count == 1


@pytest.mark.asyncio
async def test_resume_does_not_send_a_chunk_that_is_still_in_the_queue(
    in_memory_adapter: Any,
) -> None:
    _seed(in_memory_adapter, {"c1": "queued", "c2": "queued"})
    recovery, queue = _recovery(in_memory_adapter, {"c1", "c2"})
    assert await recovery.recover_source(source_id="src-1", database_name="default") is False
    queue.enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_automatic_pass_still_waits(in_memory_adapter: Any) -> None:
    _seed(in_memory_adapter, {"c1": "queued"})
    recovery, queue = _recovery(in_memory_adapter, set())
    await recovery.reconcile_database(database_name="default")
    queue.enqueue.assert_not_awaited()
