# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Full ``queue:task:*`` sweeps load hashes by pipelined HGETALL, in batches.

Every scan site in ``QueueClient`` (cancel-by-metadata, cancel-all, the two
in-flight sets, the ``task_exists_for_*`` checks, completed-task cleanup)
used to await one HGETALL per key — a user's Stop click during a large
extraction cost one Valkey round trip per task hash on the request. They now
share ``_iter_task_records``: SCAN with ``COUNT = task_scan_batch_size`` and
one pipelined HGETALL per batch.

fakeredis backs these so the assertions are about real key state; the client's
own per-key ``hgetall`` is counted so any sweep that falls back to one round
trip per key fails loudly.
"""

from __future__ import annotations

import json
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from fakeredis import aioredis
from valkey.asyncio import Valkey

from chaoscypher_core.constants import QUEUE_LLM, QUEUE_OPERATIONS
from chaoscypher_core.queue.client import QueueClient


BATCH = 2  # small, so five tasks span several SCAN pages and pipeline batches
SOURCE = "src-1"
DB = "default"


class _Harness:
    """A QueueClient on fakeredis counting pipelines, per-key HGETALLs and SCAN hints."""

    def __init__(self) -> None:
        # ``Any``: the spies below replace bound methods on the instance.
        self.valkey: Any = cast("Any", aioredis.FakeRedis())
        self.client = QueueClient()
        self.client.client = cast("Valkey", self.valkey)
        self.client._connected = True
        self.client._task_scan_batch_size = BATCH
        self.client._persist_cancellation_to_db = MagicMock()  # type: ignore[method-assign]
        self.pipelines = 0
        self.scan_counts: list[Any] = []
        self.per_key_hgetalls: list[Any] = []
        real_pipeline = self.valkey.pipeline
        real_scan_iter = self.valkey.scan_iter
        real_hgetall = self.valkey.hgetall

        def _pipeline(*args: Any, **kwargs: Any) -> Any:
            self.pipelines += 1
            return real_pipeline(*args, **kwargs)

        def _scan_iter(*args: Any, **kwargs: Any) -> Any:
            self.scan_counts.append(kwargs.get("count"))
            return real_scan_iter(*args, **kwargs)

        def _hgetall(key: Any) -> Any:
            self.per_key_hgetalls.append(key)
            return real_hgetall(key)

        self.valkey.pipeline = _pipeline
        self.valkey.scan_iter = _scan_iter
        self.valkey.hgetall = _hgetall

    async def add(
        self,
        task_id: str,
        *,
        status: str,
        operation: str = "extract_chunk",
        queue: str = QUEUE_LLM,
        source_id: str = SOURCE,
        data: dict[str, Any] | None = None,
    ) -> None:
        mapping = {
            "task_id": task_id,
            "queue": queue,
            "operation": operation,
            "status": status,
            "priority": "50",
            "created_at": "2026-11-01T00:00:00+00:00",
            "data": json.dumps(data or {}),
            "metadata": json.dumps({"source_id": source_id, "database_name": DB}),
            "attempts": "0",
            "payload_version": "1",
        }
        await self.valkey.hset(f"queue:task:{task_id}", mapping=mapping)
        if status in ("queued", "running"):
            # Live tasks carry a heartbeat STRING under the same glob.
            await self.valkey.set(f"queue:task:{task_id}:heartbeat", "1")


async def _populated() -> _Harness:
    h = _Harness()
    for i in range(3):
        await h.add(f"c{i}", status="running", data={"chunk_task_id": f"ct{i}"})
    await h.add("v0", status="queued", operation="vision_page", data={"page_id": "p0"})
    await h.add("done", status="completed", queue=QUEUE_OPERATIONS, operation="import")
    await h.add("other", status="queued", source_id="src-2", data={"chunk_task_id": "x"})
    h.pipelines = 0
    return h


@pytest.mark.asyncio
async def test_iter_task_records_matches_get_task_and_batches() -> None:
    """Every hash comes back decoded exactly like ``get_task``, one pipeline per batch."""
    h = await _populated()
    records = {task_id: rec async for task_id, rec in h.client._iter_task_records()}

    assert set(records) == {"c0", "c1", "c2", "v0", "done", "other"}  # no heartbeat keys
    assert h.pipelines == 3  # ceil(6 / BATCH) pipelined HGETALL batches
    assert h.scan_counts == [BATCH]
    assert h.per_key_hgetalls == []

    assert records == {tid: await h.client.get_task(tid) for tid in records}
    assert records["c1"]["data"] == {"chunk_task_id": "ct1"}
    assert records["other"]["metadata"] == {"source_id": "src-2", "database_name": DB}


@pytest.mark.asyncio
async def test_in_flight_sets_and_exists_checks_use_the_pipelined_sweep() -> None:
    h = await _populated()

    chunks = await h.client.in_flight_chunk_task_ids(source_id=SOURCE, database_name=DB)
    pages = await h.client.in_flight_vision_page_ids(source_id=SOURCE, database_name=DB)
    exists = await h.client.task_exists_for_source(
        source_id=SOURCE, database_name=DB, operations=["vision_page"]
    )
    missing = await h.client.task_exists_for_source(
        source_id="nope", database_name=DB, operations=["extract_chunk"]
    )

    assert chunks == {"ct0", "ct1", "ct2"}
    assert pages == {"p0"}
    assert exists is True
    assert missing is False
    assert h.scan_counts == [BATCH] * 4
    assert h.per_key_hgetalls == []


@pytest.mark.asyncio
async def test_cancel_by_metadata_uses_the_pipelined_sweep() -> None:
    h = await _populated()

    cancelled = await h.client.cancel_by_metadata({"source_id": SOURCE})

    assert cancelled == 4  # c0-c2 running + v0 queued; not "done", not src-2
    assert await h.valkey.exists("queue:task:v0") == 0  # queued -> guarded delete
    for i in range(3):
        assert await h.valkey.hget(f"queue:task:c{i}", "status") == b"cancelled"
        assert await h.valkey.get(f"queue:cancel:c{i}") == b"1"
    assert await h.valkey.hget("queue:task:other", "status") == b"queued"
    assert h.per_key_hgetalls == []


@pytest.mark.asyncio
async def test_cancel_all_and_cleanup_use_the_pipelined_sweep() -> None:
    h = await _populated()

    cancelled = await h.client.cancel_all_tasks(queue=QUEUE_LLM)
    removed = await h.client.clear_old_completed_tasks()

    assert cancelled == 5  # every live LLM task
    # The five now-cancelled hashes and the completed one, across three
    # SCAN/pipeline batches; heartbeat strings untouched.
    assert removed == 6
    assert [k async for k in h.valkey.scan_iter(match="queue:task:*") if k.count(b":") == 2] == []
    assert await h.valkey.exists("queue:task:c0:heartbeat") == 1
    # Only ``cancel_tasks_batch``'s own per-id reads (one per cancelled task);
    # neither sweep fell back to per-key HGETALL.
    assert len(h.per_key_hgetalls) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("queues", "list_key"), [(None, "queue:recent"), ([QUEUE_LLM], f"queue:{QUEUE_LLM}:recent")]
)
async def test_the_recent_total_leaves_out_expired_tasks(
    queues: list[str] | None, list_key: str
) -> None:
    """The rows skip them, so counting them promised pages with nothing on them."""
    h = _Harness()
    await h.add("live", status="completed")
    await h.valkey.rpush(list_key, "expired-1", "expired-2", "live")

    assert await h.client.get_recent_tasks_count(queues=queues) == 1
    first_page = await h.client.get_recent_tasks(limit=1, queues=queues)
    assert [record["task_id"] for record in first_page] == ["live"]


@pytest.mark.asyncio
async def test_cleanup_counts_a_key_scan_returned_twice_once() -> None:
    """SCAN may repeat a key while the keyspace is being resized."""
    h = _Harness()
    await h.add("done", status="completed")

    async def scan_iter(*, match: str, count: int | None = None) -> Any:
        if match == "queue:task:*":
            for _ in range(BATCH + 1):
                yield b"queue:task:done"

    h.valkey.scan_iter = scan_iter

    assert await h.client.clear_old_completed_tasks() == 1
    assert await h.valkey.exists("queue:task:done") == 0
