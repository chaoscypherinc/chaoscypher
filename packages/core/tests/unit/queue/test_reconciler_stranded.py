# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A queued task that sits in neither set goes back to the queue.

The worker takes a task out of ``pending`` before it adds it to ``running``. A
kill between the two left a hash reading ``queued`` that no recovery step ever
looked at. These tests run the shipped Lua against a Lua-capable fake.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import pytest
from fakeredis import aioredis

from chaoscypher_core.queue import reconciler
from chaoscypher_core.queue.client import QueueClient, compose_pending_score
from chaoscypher_core.queue.reconciler import reconcile_queue


if TYPE_CHECKING:
    from valkey.asyncio import Valkey

PENDING = "queue:llm:pending"
RUNNING = "queue:llm:running"


class _Clock:
    """The reconciler's wall clock, moved by hand."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(reconciler, "time", fake, raising=False)
    return fake


@pytest.fixture
def valkey() -> aioredis.FakeRedis:
    return aioredis.FakeRedis()


@pytest.fixture
def client(valkey: aioredis.FakeRedis) -> QueueClient:
    queue_client = QueueClient()
    queue_client.client = cast("Valkey", valkey)
    return queue_client


async def _task(valkey: aioredis.FakeRedis, task_id: str = "t1", **fields: Any) -> None:
    await valkey.hset(
        f"queue:task:{task_id}",
        mapping={
            "task_id": task_id,
            "queue": "llm",
            "status": "queued",
            "priority": "50",
            "attempts": "1",
            "data": "{}",
            "metadata": "{}",
            **fields,
        },
    )


async def _pass(client: QueueClient, clock: _Clock, seconds: float = 0) -> int:
    """One reconcile pass, ``seconds`` after the last."""
    clock.now += seconds
    assert client.client is not None
    # the throttle key expires on the server's clock, which the test does not move
    await client.client.delete("queue:llm:stranded_sweep")
    return (await reconcile_queue(client, "llm")).to_dict().get("recovered_stranded", 0)


async def test_a_stranded_task_is_queued_again(
    client: QueueClient, valkey: aioredis.FakeRedis, clock: _Clock
) -> None:
    await _task(valkey)
    assert await _pass(client, clock) == 0  # may be a claim under way
    assert await _pass(client, clock, 60) == 1
    assert await valkey.zrange(PENDING, 0, -1, withscores=True) == [
        (b"t1", compose_pending_score(50.0, 1))
    ]
    assert await valkey.hget("queue:task:t1", "attempts") == b"1"
    assert await valkey.hget("queue:llm:recovery_counters", "recovered_stranded") == b"1"
    assert await _pass(client, clock, 60) == 0
    assert await valkey.get("queue:llm:seq") == b"1"


async def test_a_recovered_task_without_a_priority_keeps_the_default_tier(
    client: QueueClient, valkey: aioredis.FakeRedis, clock: _Clock
) -> None:
    """Both recoveries once put it in tier 0, behind all other work; a retry read 50."""
    await _task(valkey, "stranded", priority="")
    await _task(valkey, "crashed", priority="", status="running", operation="op")
    await valkey.sadd("queue:llm:running", "crashed")
    client.get_retry_policy = lambda *_: True  # type: ignore[method-assign]

    await _pass(client, clock)
    await _pass(client, clock, 60)

    scores = dict(await valkey.zrange(PENDING, 0, -1, withscores=True))
    assert {task_id: round(score) for task_id, score in scores.items()} == {
        b"stranded": 50,
        b"crashed": 50,
    }


async def test_a_stranded_task_goes_behind_the_tasks_already_waiting(
    client: QueueClient, valkey: aioredis.FakeRedis, clock: _Clock
) -> None:
    """Its bare priority would sort it ahead of its whole tier; and no digit is lost."""
    await valkey.set("queue:llm:seq", 123_456)
    await valkey.zadd(PENDING, {"waiting": compose_pending_score(50.0, 123_456)})
    await _task(valkey)
    await _pass(client, clock)
    assert await _pass(client, clock, 60) == 1
    # the worker pops the highest score first; only the pass that requeued drew a number
    assert await valkey.zrevrange(PENDING, 0, -1) == [b"waiting", b"t1"]
    assert await valkey.zscore(PENDING, "t1") == compose_pending_score(50.0, 123_457)


async def test_a_task_seen_for_a_moment_only_is_left_alone(
    client: QueueClient, valkey: aioredis.FakeRedis, clock: _Clock
) -> None:
    await _task(valkey)
    await _pass(client, clock)
    assert await _pass(client, clock, 5) == 0
    assert await valkey.zcard(PENDING) == 0


@pytest.mark.parametrize("where", ["pending", "running", "heartbeat", "completed", "other_queue"])
async def test_an_accounted_for_task_is_left_alone(
    client: QueueClient, valkey: aioredis.FakeRedis, clock: _Clock, where: str
) -> None:
    fields = {"completed": {"status": "completed"}, "other_queue": {"queue": "operations"}}
    await _task(valkey, **fields.get(where, {}))
    if where == "pending":
        await valkey.zadd(PENDING, {"t1": 7})
    if where in {"running", "heartbeat"}:
        await valkey.set("queue:task:t1:heartbeat", "1")
    if where == "running":
        await valkey.sadd(RUNNING, "t1")
    await _pass(client, clock)
    assert await _pass(client, clock, 600) == 0
    expected = [(b"t1", 7.0)] if where == "pending" else []
    assert await valkey.zrange(PENDING, 0, -1, withscores=True) == expected


async def test_the_wait_starts_again_after_the_task_was_claimed(
    client: QueueClient, valkey: aioredis.FakeRedis, clock: _Clock
) -> None:
    await _task(valkey)
    await _pass(client, clock)
    await valkey.zadd(PENDING, {"t1": 50})
    await _pass(client, clock, 600)
    await valkey.zrem(PENDING, "t1")
    assert await _pass(client, clock, 600) == 0
    assert await _pass(client, clock, 60) == 1


async def test_a_task_claimed_while_the_scan_ran_is_not_queued_twice(
    client: QueueClient, valkey: aioredis.FakeRedis, clock: _Clock
) -> None:
    """The decision is made inside the script, on the state at that moment."""
    await _task(valkey)
    await _pass(client, clock)
    script = client._eval_cached_script

    async def claim_first(attr: str, *args: Any) -> Any:
        if attr == "_requeue_stranded_sha":
            await valkey.sadd(RUNNING, "t1")
            await valkey.set("queue:task:t1:heartbeat", "1")
        return await script(attr, *args)

    client._eval_cached_script = claim_first  # type: ignore[method-assign]
    assert await _pass(client, clock, 60) == 0
    assert await valkey.zcard(PENDING) == 0


async def test_the_scan_runs_once_a_minute_at_most(
    client: QueueClient, valkey: aioredis.FakeRedis
) -> None:
    await _task(valkey)
    await reconcile_queue(client, "llm")
    assert 0 < await valkey.ttl("queue:llm:stranded_sweep") <= 60
    client._load_task_records = AsyncMock(side_effect=AssertionError)  # type: ignore[method-assign]
    await reconcile_queue(client, "llm")
    client._load_task_records.assert_not_awaited()


async def test_a_failing_scan_keeps_the_rest_of_the_pass(
    client: QueueClient, valkey: aioredis.FakeRedis
) -> None:
    await valkey.sadd(RUNNING, "gone")
    client._load_task_records = AsyncMock(side_effect=ConnectionError)  # type: ignore[method-assign]
    stats = await reconcile_queue(client, "llm")
    assert stats.recovered_orphans == 1
    assert await valkey.hget("queue:llm:recovery_counters", "recovered_orphans") == b"1"
