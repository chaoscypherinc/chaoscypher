# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for TriggerExecutor.publish_event_sync backpressure semantics."""

import asyncio
from unittest.mock import MagicMock

import pytest

from chaoscypher_core.services.workflows.triggers.engine.executor import (
    EventPublishResult,
    TriggerExecutor,
)


def _bare_executor() -> TriggerExecutor:
    return TriggerExecutor(
        trigger_service=MagicMock(),
        workflow_service=MagicMock(),
        tool_service=MagicMock(),
        llm_service=MagicMock(),
        graph_repository=MagicMock(),
        search_repository=MagicMock(),
        database_name="test_db",
        execute_workflow_fn=MagicMock(),
    )


def _executor(maxsize: int = 0) -> TriggerExecutor:
    ex = TriggerExecutor(
        trigger_service=MagicMock(),
        workflow_service=MagicMock(),
        tool_service=MagicMock(),
        llm_service=MagicMock(),
        graph_repository=MagicMock(),
        search_repository=MagicMock(),
        database_name="test_db",
        execute_workflow_fn=MagicMock(),
    )
    # Replace queue with a tiny one we can fill
    ex.event_queue = asyncio.Queue(maxsize=maxsize)
    return ex


def test_publish_success_returns_published_true() -> None:
    ex = _executor(maxsize=5)
    result = ex.publish_event_sync("node.created", {"id": "n1"})
    assert isinstance(result, EventPublishResult)
    assert result.published is True
    assert result.dropped is False
    assert result.reason is None


def test_publish_queue_full_returns_dropped_result_and_counts() -> None:
    ex = _executor(maxsize=1)
    ex.event_queue.put_nowait({"filler": True})
    result = ex.publish_event_sync("node.created", {"id": "n2"})
    assert result.published is False
    assert result.dropped is True
    assert result.reason == "queue_full"
    assert ex.events_dropped_total == 1


def test_publish_multiple_drops_accumulate_counter() -> None:
    ex = _executor(maxsize=1)
    ex.event_queue.put_nowait({"filler": True})
    ex.publish_event_sync("x", {})
    ex.publish_event_sync("x", {})
    assert ex.events_dropped_total == 2


def test_default_event_queue_is_bounded() -> None:
    """A freshly constructed executor has a bounded queue, so a stalled consumer
    triggers backpressure (drops) instead of unbounded memory growth.
    """
    ex = _bare_executor()
    assert ex.event_queue.maxsize > 0


@pytest.mark.asyncio
async def test_stop_cancels_running_event_loop_task() -> None:
    """start() launches the event-processing task; stop() cancels and clears it."""
    ex = _bare_executor()
    await ex.start()
    assert ex.is_running is True
    assert ex._process_task is not None

    await ex.stop()
    assert ex.is_running is False
    assert ex._process_task is None


def _recording(handled: list[str]) -> TriggerExecutor:
    """An executor whose triggers are looked up (and found empty) one event at a time."""
    ex = _bare_executor()
    ex._event_queue_timeout = 0.01
    ex.trigger_service.list_triggers.side_effect = lambda event_source, enabled: (
        handled.append(event_source) or []
    )
    return ex


async def _until(count: int, handled: list[str]) -> None:
    async with asyncio.timeout(5):
        while len(handled) < count:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_a_replaced_dispatcher_hands_its_events_on() -> None:
    """A settings save replaced it, and what waited in its queue was gone."""
    handled: list[str] = []
    old, new = _recording([]), _recording(handled)
    old.publish_event_sync("waits", {})

    new.take_over(old)
    old.publish_event_sync("from a task that still runs", {})
    await new.start()
    await _until(2, handled)
    await new.stop()

    assert handled == ["waits", "from a task that still runs"]


@pytest.mark.asyncio
async def test_a_replaced_dispatcher_ends_the_event_it_is_on() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    ended: list[str] = []
    old, new = _bare_executor(), _bare_executor()

    async def slow(event: dict[str, str]) -> None:
        entered.set()
        await release.wait()
        ended.append(event["source"])

    old._handle_event = slow  # type: ignore[method-assign,assignment]
    await old.start()
    old.publish_event_sync("slow", {})
    await entered.wait()

    new.take_over(old)
    await new.start()
    loop = old._process_task
    assert loop is not None and not loop.done()
    release.set()
    await asyncio.wait_for(loop, 5)
    await new.stop()

    assert ended == ["slow"]


@pytest.mark.asyncio
async def test_a_stop_also_stops_the_event_a_replaced_dispatcher_is_on() -> None:
    old, new = _bare_executor(), _bare_executor()
    entered = asyncio.Event()

    async def endless(event: dict[str, str]) -> None:
        entered.set()
        await asyncio.Event().wait()

    old._handle_event = endless  # type: ignore[method-assign,assignment]
    await old.start()
    old.publish_event_sync("x", {})
    await entered.wait()
    new.take_over(old)
    await new.start()
    await asyncio.wait_for(new.stop(), 5)

    assert old._process_task is not None and old._process_task.done()


@pytest.mark.asyncio
async def test_finish_handles_what_waits_and_then_stops() -> None:
    handled: list[str] = []
    ex = _recording(handled)
    await ex.start()
    for name in ("a", "b", "c"):
        ex.publish_event_sync(name, {})
    await asyncio.wait_for(ex.finish(), 5)

    assert handled == ["a", "b", "c"]
    assert not ex.is_running
    assert ex._process_task is None
