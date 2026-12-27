# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A re-run or a cancel, met by a chunk that waits or a task that got lost.

Three rules meet here: a job reopened by a chunk re-run sends only that chunk, a
rate-limited chunk waits on the queue as long as the provider asked, and a late
end of a cancelled job leaves its source alone.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest

from chaoscypher_core.exceptions import LLMRateLimitError
from chaoscypher_core.operations.extraction.chunk_extraction_service import (
    ChunkExtractionOperationsService,
)
from chaoscypher_core.services.sources.recovery import SourceRecovery


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter


_SOURCE = "src"
_JOB = "job"
_SETTINGS = SimpleNamespace(
    retries=SimpleNamespace(extraction_chunk_max=3),
    priorities=SimpleNamespace(background=10),
)


def _seed(adapter: SqliteAdapter, status: str) -> None:
    """A source with one completed chunk ("again") and one that failed for good ("old")."""
    adapter.create_source(
        {
            "id": _SOURCE,
            "database_name": "default",
            "filename": "a.txt",
            "filepath": "a.txt",
            "file_type": "txt",
            "file_size": 1,
            "content_hash": "hash-a",
            "status": status,
            "auto_analyze": False,
        }
    )
    adapter.create_extraction_job(job_id=_JOB, source_id=_SOURCE, database_name="default")
    adapter.update_extraction_job(_JOB, {"status": "running", "total_chunks": 2})
    for index, (task_id, state) in enumerate((("again", "completed"), ("old", "failed"))):
        adapter.create_chunk_task(
            task_id=task_id, job_id=_JOB, database_name="default", chunk_index=index
        )
        adapter.update_chunk_task(task_id, {"status": state, "small_chunk_ids": [task_id]})


async def _rate_limited(adapter: SqliteAdapter) -> AsyncMock:
    """The provider refuses chunk "again" for 45 s; the requeue it led to."""
    service = ChunkExtractionOperationsService(source_repository=adapter)
    requeue = AsyncMock(return_value="queue-2")
    with patch.object(service, "queue_extract_chunk", requeue):
        await service._handle_chunk_failure(
            adapter=adapter,
            exc=LLMRateLimitError(provider="openai", retry_after=45),
            chunk_task_id="again",
            job_id=_JOB,
            database_name="default",
            chunk_index=0,
            settings=_SETTINGS,
            data={"small_chunk_ids": ["again"]},
        )
    return requeue


async def _recovery_sends(adapter: SqliteAdapter, in_flight: set[str] | Exception) -> Any:
    """What recovery would send for the source, given what the queue says is in flight."""
    queue = AsyncMock()
    queue.task_exists_for_source = AsyncMock(return_value=False)
    queue.in_flight_chunk_task_ids = AsyncMock(
        side_effect=in_flight if isinstance(in_flight, Exception) else None,
        return_value=in_flight,
    )
    source = adapter.get_source(_SOURCE, "default")
    assert source is not None
    return await SourceRecovery(adapter=adapter, queue_client=queue)._classify(
        source=source, database_name="default"
    )


@pytest.mark.asyncio
async def test_a_rate_limited_rerun_waits_and_comes_back_alone(
    in_memory_adapter: SqliteAdapter,
) -> None:
    adapter = in_memory_adapter
    _seed(adapter, "committed")
    adapter.complete_extraction_job(_JOB)
    adapter.reset_chunk_task_for_rerun(task_id="again", source_id=_SOURCE)
    long_ago = datetime.now(UTC) - timedelta(days=1)
    adapter.start_chunk_task("again")

    requeue = await _rate_limited(adapter)

    assert requeue.await_args is not None
    assert requeue.await_args.kwargs["delay_seconds"] == 45
    adapter.update_chunk_task("again", {"queued_at": long_ago})
    adapter.update_source_columns(
        source_id=_SOURCE, database_name="default", updates={"last_activity_at": long_ago}
    )
    # Waiting on the queue: neither sent twice nor finalized without it.
    assert await _recovery_sends(adapter, {"again"}) is None
    assert await _recovery_sends(adapter, ConnectionError("queue down")) is None
    # Its queue task is lost: this chunk only, not the one that had failed before.
    sent = await _recovery_sends(adapter, set())
    assert [one["data"]["chunk_task_id"] for one in sent["compound"]] == ["again"]


@pytest.mark.asyncio
async def test_a_cancelled_job_gets_nothing_back(in_memory_adapter: SqliteAdapter) -> None:
    """Cancelled while a chunk was at the provider: no late answer or lost task revives it."""
    adapter = in_memory_adapter
    _seed(adapter, "extracting")
    adapter.update_chunk_task("again", {"status": "pending"})
    adapter.start_chunk_task("again")
    # What the cancel endpoint writes.
    adapter.update_extraction_job(_JOB, {"status": "cancelled"})
    adapter.cancel_extraction(_SOURCE)

    await _rate_limited(adapter)

    assert await _recovery_sends(adapter, set()) is None
    source = adapter.get_source(_SOURCE, "default")
    job = adapter.get_extraction_job(_JOB)
    assert source is not None
    assert job is not None
    assert (source["status"], source["error_message"], job["status"]) == (
        "indexed",
        None,
        "cancelled",
    )
    # The lost task delivered again: skipped before the model is asked.
    result = await ChunkExtractionOperationsService(
        source_repository=adapter
    )._extract_chunk_handler(
        {
            "chunk_task_id": "again",
            "job_id": _JOB,
            "database_name": "default",
            "chunk_index": 0,
            "small_chunk_ids": ["again"],
        }
    )
    assert result["skipped"] is True
