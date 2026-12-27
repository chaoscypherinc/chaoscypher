# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A database about to be deleted: its tasks stop, every other database's go on.

The real queue client, worker and Lua scripts over fakeredis.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from fakeredis import aioredis
from valkey.asyncio import Valkey

from chaoscypher_core.constants import QUEUE_LLM, QUEUE_OPERATIONS
from chaoscypher_core.queue.client import QueueClient, QueueUnavailableError
from chaoscypher_core.queue.task_database import cancel_database_tasks
from chaoscypher_core.queue.worker import QueueWorker


@pytest.fixture
def client() -> QueueClient:
    """A queue client on an empty server."""
    queue = QueueClient()
    queue.client = cast("Valkey", aioredis.FakeRedis())
    queue._connected = True
    queue._persist_cancellation_to_db = MagicMock()  # type: ignore[method-assign]
    return queue


async def _add(
    client: QueueClient,
    *,
    data: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    queue: str = QUEUE_OPERATIONS,
) -> str:
    return await client.enqueue_task(
        queue=queue, operation="job", data=data or {}, metadata=metadata
    )


async def _status(client: QueueClient, task_id: str) -> str:
    task = await client.get_task(task_id)
    assert task is not None
    return str(task["status"])


async def _waiting(client: QueueClient, queue: str) -> set[str]:
    raw = await cast("Any", client.client).zrange(f"queue:{queue}:pending", 0, -1)
    return {task_id.decode() for task_id in raw}


@pytest.mark.asyncio
async def test_only_the_tasks_of_that_database_are_cancelled(client: QueueClient) -> None:
    """In both queues, wherever the name stands; a like name or no name is another's."""
    ours = [
        await _add(client, metadata={"database_name": "work"}),
        await _add(client, data={"database_name": "work"}),
        await _add(client, data={"database_name": "work"}, queue=QUEUE_LLM),
    ]
    others = [
        await _add(client, metadata={"database_name": "work-2"}),
        await _add(client, data={"database_name": "wor"}),
        await _add(client, metadata={"database_name": "Work"}),
        await _add(client, metadata={"database_name": "default"}),
        await _add(client, metadata={"source_id": "work"}),
        # Names two databases: the worker refuses it.
        await _add(client, data={"database_name": "work"}, metadata={"database_name": "home"}),
    ]

    assert await cancel_database_tasks(client, "work") == 0

    assert [await _status(client, task_id) for task_id in ours] == ["cancelled"] * 3
    assert [await _status(client, task_id) for task_id in others] == ["queued"] * 6
    assert await _waiting(client, QUEUE_OPERATIONS) == set(others)
    assert await _waiting(client, QUEUE_LLM) == set()


@pytest.mark.asyncio
async def test_a_running_task_is_counted_until_its_handler_ends(client: QueueClient) -> None:
    """The cancel writes its status at once, but the handler goes on writing."""
    started, finish = asyncio.Event(), asyncio.Event()

    async def job(data: Any, metadata: Any = None, task_id: str = "") -> str:
        started.set()
        await finish.wait()
        await _add(client, metadata=metadata)  # the next step of the pipeline
        return "ok"

    client.register_handlers(QUEUE_OPERATIONS, {"job": job})
    config = {"concurrency": 1, "max_tries": 1, "timeout": 60}
    worker = QueueWorker(
        client=cast("Valkey", client.client),
        queues_config={QUEUE_OPERATIONS: config},
        handlers=client.handlers,
        queue_client=client,
    )
    task_id = await _add(client, metadata={"database_name": "work"})
    await cast("Any", client.client).zrem(f"queue:{QUEUE_OPERATIONS}:pending", task_id)
    run = asyncio.create_task(
        worker._process_task(task_id, QUEUE_OPERATIONS, config, asyncio.Semaphore(1))
    )
    await started.wait()

    assert await cancel_database_tasks(client, "work") == 1
    assert await client.is_task_cancelled(task_id)
    assert await cancel_database_tasks(client, "other") == 0
    assert await cancel_database_tasks(client, "work") == 1  # asked again: still at it

    finish.set()
    await run
    assert len(await _waiting(client, QUEUE_OPERATIONS)) == 1
    assert await cancel_database_tasks(client, "work") == 0
    assert await _waiting(client, QUEUE_OPERATIONS) == set()


@pytest.mark.asyncio
async def test_a_step_queued_while_the_first_scan_ran_is_found(
    client: QueueClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task can end, its next step queued, between the scan and the look at its heartbeat."""
    await _add(client, metadata={"database_name": "work"})
    real_cancel = client.cancel_tasks_batch
    late: list[str] = []

    async def cancel(task_ids: list[str]) -> dict[str, Any]:
        if not late:
            late.append(await _add(client, metadata={"database_name": "work"}))
        return await real_cancel(task_ids)

    monkeypatch.setattr(client, "cancel_tasks_batch", cancel)

    assert await cancel_database_tasks(client, "work") == 0
    assert await _status(client, late[0]) == "cancelled"


@pytest.mark.asyncio
async def test_a_queue_that_is_not_connected_is_not_an_empty_one() -> None:
    """The caller must know that nothing was looked at."""
    with pytest.raises(QueueUnavailableError):
        await cancel_database_tasks(QueueClient(), "work")
