# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Work and cancels the queue lost: a stop, a failure, a long limit, a rate limit.

The real worker, queue client and Lua scripts over fakeredis.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fakeredis import aioredis
from valkey.asyncio import Valkey

from chaoscypher_core.constants import QUEUE_LLM, QUEUE_OPERATIONS
from chaoscypher_core.exceptions import LLMRateLimitError, LLMServiceError
from chaoscypher_core.queue import client as client_module
from chaoscypher_core.queue import service as service_module
from chaoscypher_core.queue.client import QueueClient, QueueUnavailableError
from chaoscypher_core.queue.handler_spec import HandlerSpec
from chaoscypher_core.queue.worker import QueueWorker


class _Queue:
    """One worker on the operations queue whose tasks run ``self.run``."""

    def __init__(self, *, max_tries: int = 1, timeout: float = 60) -> None:
        self.valkey = aioredis.FakeRedis()
        self.client = QueueClient()
        self.client.client = cast("Valkey", self.valkey)
        self.client._connected = True
        self.config = {"concurrency": 1, "max_tries": max_tries, "timeout": timeout}
        self.client.register_handlers(
            QUEUE_OPERATIONS,
            {"work": HandlerSpec(self._work, retry_on_crash=True, retry_on_transient=True)},
        )
        self.worker = QueueWorker(
            client=cast("Valkey", self.valkey),
            queues_config={QUEUE_OPERATIONS: self.config},
            handlers=self.client.handlers,
            queue_client=self.client,
            poll_interval=0.001,
        )
        self.raises: Exception | None = None
        self.cancel_first = False

    async def _work(self, data: Any, metadata: Any = None, task_id: str = "") -> str:
        if self.cancel_first:
            assert await self.client.cancel_task(task_id)
        if self.raises is not None:
            raise self.raises
        return "ok"

    async def process(self) -> str:
        """Queue one task and run it as the poller does; return its id."""
        task_id = await self.client.enqueue(QUEUE_OPERATIONS, "work", {})
        await self.valkey.zrem(f"queue:{QUEUE_OPERATIONS}:pending", task_id)
        await self.valkey.sadd(f"queue:{QUEUE_OPERATIONS}:running", task_id)
        self.worker._running = True
        slot = asyncio.Semaphore(1)
        await slot.acquire()
        await self.worker._process_task(task_id, QUEUE_OPERATIONS, self.config, slot)
        return task_id

    async def field(self, task_id: str, name: str) -> str:
        return ((await self.valkey.hget(f"queue:task:{task_id}", name)) or b"").decode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [ValueError("bad"), LLMServiceError("ollama", reason="gone")], ids=type
)
async def test_a_failure_does_not_undo_a_cancel(error: Exception) -> None:
    queue = _Queue()
    queue.cancel_first, queue.raises = True, error

    task_id = await queue.process()

    assert await queue.field(task_id, "status") == "cancelled"
    # A cancelled task is not kept as long as a failed one.
    assert await queue.valkey.ttl(f"queue:task:{task_id}") <= int(
        await queue.field(task_id, "result_ttl")
    )


@pytest.mark.asyncio
async def test_a_failure_nobody_cancelled_stays_failed() -> None:
    queue = _Queue()
    queue.raises = ValueError("bad")
    assert await queue.field(await queue.process(), "status") == "failed"


@pytest.mark.asyncio
async def test_a_stop_leaves_what_the_reconciler_needs() -> None:
    """The set names the tasks of other workers, and those whose end was not recorded."""
    queue = _Queue()
    running = f"queue:{QUEUE_OPERATIONS}:running"
    queue.worker._install_signal_handlers = lambda: None  # type: ignore[method-assign]
    stop = asyncio.create_task(queue.worker.run())
    await asyncio.sleep(0.05)
    await queue.valkey.sadd(running, "elsewhere")
    queue.worker.request_shutdown()
    await asyncio.wait_for(stop, 5)

    assert await queue.valkey.smembers(running) == {b"elsewhere"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("asked", "least"), [(120, 120), (86_400, 600)])
async def test_a_retry_waits_as_long_as_the_provider_asked(asked: int, least: int) -> None:
    queue = _Queue(max_tries=3)
    queue.raises = LLMRateLimitError("openai", retry_after=asked)
    before = time.time()

    task_id = await queue.process()

    assert await queue.field(task_id, "status") == "queued"
    assert before + least <= float(await queue.field(task_id, "retry_after")) < before + least + 30


def test_only_a_rate_limit_says_how_long_to_wait() -> None:
    assert service_module.provider_wait_seconds(LLMRateLimitError("openai")) == 0
    assert service_module.provider_wait_seconds(ValueError("retry after 60")) == 0


@pytest.mark.asyncio
async def test_a_delayed_task_carries_its_time() -> None:
    queue = _Queue()
    now, later = [
        await queue.client.enqueue(QUEUE_OPERATIONS, "work", {}, delay_seconds=delay)
        for delay in (0, 90)
    ]
    assert await queue.field(now, "retry_after") == ""
    assert float(await queue.field(later, "retry_after")) > time.time() + 80


@pytest.mark.asyncio
@pytest.mark.parametrize("bulk", [False, True])
async def test_a_cancel_outlives_the_longest_run_of_its_queue(
    monkeypatch: pytest.MonkeyPatch, bulk: bool
) -> None:
    """workers.yaml may let an operations task run longer than any setting says."""
    queue = _Queue()
    queue.client._worker_timeouts = {QUEUE_LLM: 600, QUEUE_OPERATIONS: 900}
    monkeypatch.setattr(
        client_module,
        "resolve_effective_worker_timeout",
        lambda name, *, default: {QUEUE_OPERATIONS: 7200}.get(name, default),
    )
    task_id = await queue.client.enqueue(QUEUE_OPERATIONS, "work", {}, metadata={"k": "v"})
    await queue.valkey.hset(f"queue:task:{task_id}", "status", "running")

    if bulk:
        await queue.client.cancel_by_metadata(metadata={"k": "v"}, queue=QUEUE_OPERATIONS)
    else:
        await queue.client.cancel_task(task_id)

    assert await queue.valkey.ttl(f"queue:cancel:{task_id}") > 7200


@pytest.mark.asyncio
@pytest.mark.parametrize("by_id", [False, True])
async def test_a_bulk_cancel_reads_the_limit_once(
    monkeypatch: pytest.MonkeyPatch, by_id: bool
) -> None:
    queue = _Queue()
    queue.client._worker_timeouts = {QUEUE_OPERATIONS: 900}
    reads: list[str] = []

    def limit(name: str, *, default: int) -> int:
        reads.append(name)
        return default

    monkeypatch.setattr(client_module, "resolve_effective_worker_timeout", limit)
    ids = [
        await queue.client.enqueue(QUEUE_OPERATIONS, "work", {}, metadata={"k": "v"})
        for _ in range(3)
    ]
    for task_id in ids:
        await queue.valkey.hset(f"queue:task:{task_id}", "status", "running")

    if by_id:
        await queue.client.cancel_tasks_batch(ids)
    else:
        await queue.client.cancel_by_metadata(metadata={"k": "v"}, queue=QUEUE_OPERATIONS)

    assert reads == [QUEUE_OPERATIONS]
    for task_id in ids:
        assert await queue.valkey.ttl(f"queue:cancel:{task_id}") > 900


@pytest.mark.asyncio
async def test_connect_reads_the_limits_of_both_queues(monkeypatch: pytest.MonkeyPatch) -> None:
    valkey = aioredis.FakeRedis()
    monkeypatch.setattr(client_module, "Valkey", lambda **_: valkey)
    from chaoscypher_core.app_config import Settings

    client = QueueClient()
    settings = Settings()
    assert await client.connect(settings)
    assert client._worker_timeouts == {
        QUEUE_LLM: settings.timeouts.llm_worker_default,
        QUEUE_OPERATIONS: settings.timeouts.operations_worker_default,
    }


@pytest.mark.asyncio
async def test_what_is_in_flight_is_unknown_without_a_queue() -> None:
    client = QueueClient()
    for ask in (client.in_flight_chunk_task_ids, client.in_flight_vision_page_ids):
        with pytest.raises(QueueUnavailableError):
            await ask(source_id="s", database_name="d")


@pytest.mark.asyncio
async def test_a_task_does_not_find_itself() -> None:
    queue = _Queue()
    scope = {"source_id": "s", "database_name": "d"}
    task_id = await queue.client.enqueue(QUEUE_OPERATIONS, "work", {}, metadata=scope)
    ask = SimpleNamespace(**scope, operations=["work"])
    assert await queue.client.task_exists_for_source(**vars(ask))
    assert not await queue.client.task_exists_for_source(**vars(ask), except_task_id=task_id)


async def _poll(queue: _Queue, until: int) -> list[str]:
    """Let the worker poll until ``until`` tasks started; return them in order."""
    started: list[str] = []

    async def process(task_id: str, _queue: str, _config: Any, slot: asyncio.Semaphore) -> None:
        started.append(task_id)
        slot.release()

    queue.worker._process_task = process  # type: ignore[method-assign,assignment]
    queue.worker._running = True
    poller = asyncio.create_task(queue.worker._poll_queue(QUEUE_OPERATIONS, queue.config))
    try:
        async with asyncio.timeout(5):
            while len(started) < until:  # noqa: ASYNC110
                await asyncio.sleep(0.005)
        await asyncio.sleep(0.05)
    finally:
        queue.worker._running = False
        await asyncio.wait_for(poller, 5)
    return started


@pytest.mark.asyncio
async def test_a_waiting_task_holds_up_nobody() -> None:
    """More of them than one page of the search, ahead of the work that is due."""
    queue = _Queue()
    pending = f"queue:{QUEUE_OPERATIONS}:pending"

    async def add(priority: int, delay: float = 0) -> str:
        return await queue.client.enqueue(
            QUEUE_OPERATIONS, "work", {}, priority=priority, delay_seconds=delay
        )

    waiting = [await add(50, 600) for _ in range(120)]
    due = [await add(50), await add(50), await add(10)]
    scores = {task_id: await queue.valkey.zscore(pending, task_id) for task_id in waiting}

    assert await _poll(queue, 3) == due
    assert {t: await queue.valkey.zscore(pending, t) for t in waiting} == scores

    # Due now: it goes first, by the place it kept.
    await queue.client.enqueue(QUEUE_OPERATIONS, "work", {}, priority=10)
    await queue.valkey.hset(f"queue:task:{waiting[7]}", "retry_after", str(time.time() - 1))
    assert (await _poll(queue, 2))[0] == waiting[7]


@pytest.mark.asyncio
async def test_a_waiting_task_of_the_lowest_priority_holds_up_nobody() -> None:
    """Its score is a little below 0, as every one of priority 0; it was not put off."""
    queue = _Queue()
    _waiting, *due = [
        await queue.client.enqueue(QUEUE_OPERATIONS, "work", {}, priority=0, delay_seconds=delay)
        for delay in (600, 0, 0)
    ]
    assert await _poll(queue, 2) == due


@pytest.mark.asyncio
async def test_a_time_that_is_no_number_is_due() -> None:
    queue = _Queue()
    task_id = await queue.client.enqueue(QUEUE_OPERATIONS, "work", {})
    await queue.valkey.hset(f"queue:task:{task_id}", "retry_after", "nan")
    assert await _poll(queue, 1) == [task_id]


@pytest.mark.asyncio
async def test_a_poll_does_not_send_the_script_each_time() -> None:
    """Also after a restart of the queue server, which forgets the scripts it knew."""
    queue = _Queue()
    sent: list[str] = []
    real = queue.valkey.execute_command

    async def spy(*args: Any, **options: Any) -> Any:
        sent.append(str(args[0]))
        return await real(*args, **options)

    queue.valkey.execute_command = spy
    for _ in range(2):
        assert await queue.worker._claim_due(QUEUE_OPERATIONS) is None
        assert await queue.worker._claim_due(QUEUE_OPERATIONS) is None
        assert sent == ["EVALSHA", "SCRIPT LOAD", "EVALSHA", "EVALSHA"]
        await real("SCRIPT FLUSH")
        sent.clear()


@pytest.mark.asyncio
async def test_a_waiting_task_never_leaves_the_pending_set() -> None:
    """A worker that dies at any moment leaves it where the next one finds it."""
    queue = _Queue()
    task_id = await queue.client.enqueue(QUEUE_OPERATIONS, "work", {}, delay_seconds=600)
    writes: list[str] = []
    real = queue.valkey.execute_command

    async def spy(*args: Any, **options: Any) -> Any:
        writes.append(str(args[0]))
        return await real(*args, **options)

    queue.valkey.execute_command = spy
    assert await _poll(queue, 0) == []

    assert writes
    assert not {"ZPOPMAX", "ZREM", "ZADD"} & set(writes)
    assert await queue.valkey.zcard(f"queue:{QUEUE_OPERATIONS}:pending") == 1
    assert await queue.field(task_id, "status") == "queued"
