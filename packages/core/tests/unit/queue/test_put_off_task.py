# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A task whose database is not ready waits for days, not for five tries in a minute.

The real worker, queue client and Lua scripts over fakeredis.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast

import pytest
from fakeredis import aioredis
from valkey.asyncio import Valkey

from chaoscypher_core.constants import OP_EXTRACT_CHUNK, QUEUE_LLM
from chaoscypher_core.exceptions import DatabaseNotReadyError
from chaoscypher_core.queue import worker as worker_module
from chaoscypher_core.queue.client import QueueClient
from chaoscypher_core.queue.handler_spec import HandlerSpec
from chaoscypher_core.queue.worker import QueueWorker
from chaoscypher_core.testing.waiting import WAIT_SECONDS, until


CONFIG = {"concurrency": 1, "max_tries": 1, "timeout": 60}
PENDING = f"queue:{QUEUE_LLM}:pending"


class _Queue:
    """One worker on one queue; ``ready`` says whether the task's database is."""

    def __init__(self) -> None:
        self.valkey = aioredis.FakeRedis()
        self.client = QueueClient()
        self.client.client = cast("Valkey", self.valkey)
        self.client._connected = True
        self.ready = False
        self.ran: list[str] = []
        self.asked = 0
        self.client.register_handlers(
            QUEUE_LLM,
            {
                OP_EXTRACT_CHUNK: HandlerSpec(
                    self._extract, retry_on_crash=True, retry_on_transient=False
                ),
                "chat": self._chat,
            },
        )
        self.worker = QueueWorker(
            client=cast("Valkey", self.valkey),
            queues_config={QUEUE_LLM: CONFIG},
            handlers=self.client.handlers,
            queue_client=self.client,
            poll_interval=0.001,
        )

    async def _extract(self, data: Any, metadata: Any = None, task_id: str = "") -> str:
        self.asked += 1
        if not self.ready:
            raise DatabaseNotReadyError("alpha", "One upgrade needs your OK.")
        self.ran.append("extract")
        return "ok"

    async def _chat(self, data: Any, metadata: Any = None, task_id: str = "") -> str:
        self.ran.append("chat")
        return "ok"

    async def poll_until(self, check: Callable[[], bool]) -> None:
        """Let the worker poll until ``check()`` holds, and finish what it began."""
        self.worker._running = True
        poller = asyncio.create_task(self.worker._poll_queue(QUEUE_LLM, CONFIG))
        try:
            await until(check)
        finally:
            self.worker._running = False
            await asyncio.wait_for(poller, WAIT_SECONDS)
            await asyncio.gather(*self.worker._active_tasks.values())

    async def task(self, task_id: str) -> dict[str, Any]:
        """The task as the queue page sees it."""
        found = await self.client.get_task(task_id)
        assert found is not None
        return found


@pytest.mark.asyncio
async def test_it_waits_without_using_a_try_and_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also an operation that is never retried, with a single try allowed."""
    queue = _Queue()
    monkeypatch.setattr(worker_module, "_PUT_OFF_SECONDS", 0.01)
    assert queue.client.get_transient_retry_policy(QUEUE_LLM, OP_EXTRACT_CHUNK) is False
    task_id = await queue.client.enqueue_task(QUEUE_LLM, OP_EXTRACT_CHUNK, {}, priority=90)

    await queue.poll_until(lambda: queue.asked > 2)
    task = await queue.task(task_id)
    assert (task["status"], task["attempts"]) == ("queued", 0)
    assert "One upgrade needs your OK." in task["waiting_reason"]
    assert "error" not in task

    queue.ready = True
    await queue.poll_until(lambda: bool(queue.ran))
    assert queue.ran == ["extract"]
    task = await queue.task(task_id)
    assert (task["status"], task["attempts"]) == ("completed", 1)
    assert "waiting_reason" not in task


@pytest.mark.asyncio
async def test_it_does_not_hold_up_other_work() -> None:
    """It lies below every tier, so the poller reaches it last."""
    queue = _Queue()
    waiting = await queue.client.enqueue_task(QUEUE_LLM, OP_EXTRACT_CHUNK, {}, priority=90)
    await queue.poll_until(lambda: queue.asked == 1)
    await queue.client.enqueue_task(QUEUE_LLM, "chat", {}, priority=1)
    await queue.poll_until(lambda: bool(queue.ran))

    assert queue.ran == ["chat"]
    assert queue.asked == 1
    assert await queue.valkey.zscore(PENDING, waiting) < 0


@pytest.mark.asyncio
async def test_it_can_be_cancelled_while_it_waits() -> None:
    queue = _Queue()
    task_id = await queue.client.enqueue_task(QUEUE_LLM, OP_EXTRACT_CHUNK, {})
    await queue.poll_until(lambda: queue.asked == 1)

    assert await queue.client.cancel_task(task_id)
    assert (await queue.task(task_id))["status"] == "cancelled"
    assert await queue.valkey.zcard(PENDING) == 0


@pytest.mark.asyncio
async def test_a_cancel_while_the_database_is_asked_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    queue = _Queue()

    async def _cancelled_meanwhile(data: Any, metadata: Any = None, task_id: str = "") -> None:
        queue.asked += 1
        monkeypatch.setattr(queue.client, "_persist_cancellation_to_db", lambda *_a: None)
        await queue.client.cancel_task(task_id)
        raise DatabaseNotReadyError("alpha")

    queue.worker.handlers[QUEUE_LLM][OP_EXTRACT_CHUNK] = _cancelled_meanwhile
    task_id = await queue.client.enqueue_task(QUEUE_LLM, OP_EXTRACT_CHUNK, {})
    await queue.poll_until(lambda: queue.asked == 1)

    assert (await queue.task(task_id))["status"] == "cancelled"
    assert await queue.valkey.zcard(PENDING) == 0


@pytest.mark.asyncio
async def test_it_fails_after_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Days, not for ever."""
    queue = _Queue()
    monkeypatch.setattr(worker_module, "_PUT_OFF_SECONDS", 0.01)
    task_id = await queue.client.enqueue_task(QUEUE_LLM, OP_EXTRACT_CHUNK, {})
    await queue.poll_until(lambda: queue.asked >= 1)
    since = float(await queue.valkey.hget(f"queue:task:{task_id}", "waiting_since"))
    await queue.valkey.hset(
        f"queue:task:{task_id}",
        "waiting_since",
        str(since - worker_module._PUT_OFF_LIMIT_SECONDS),
    )
    asked = queue.asked
    await queue.poll_until(lambda: queue.asked > asked)

    task = await queue.task(task_id)
    assert task["status"] == "failed"
    assert "7 days" in task["error"]
    assert "alpha" in task["error"]
    assert await queue.valkey.zcard(PENDING) == 0
