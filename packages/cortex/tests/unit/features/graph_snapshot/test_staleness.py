# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for staleness-based snapshot auto-refresh in the GET endpoint.

Calls endpoint functions directly with mocked deps — same pattern as
``test_api.py``.  No TestClient needed; no Valkey needed.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fakeredis import aioredis
from fastapi import Response
from valkey.asyncio import Valkey

from chaoscypher_core.ports.storage_graph_snapshot import SnapshotStalenessInfo
from chaoscypher_core.queue import QueueClient
from chaoscypher_core.services.graph.snapshot.models import (
    GraphBreakdown,
    GraphStats,
)
from chaoscypher_cortex.features.graph_snapshot.api import get_snapshot
from chaoscypher_cortex.features.graph_snapshot.service import GraphSnapshotFeatureService


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_FAKE_USER = "testuser"

_FAKE_SETTINGS = MagicMock()
_FAKE_SETTINGS.current_database = "default"
_FAKE_SETTINGS.priorities.background = 5
# Real numeric values so timedelta(seconds=...) and `>` comparisons work
# against MagicMock attribute access. Mirrors GraphSnapshotSettings defaults.
_FAKE_SETTINGS.graph_snapshot.staleness_threshold_seconds = 3600
_FAKE_SETTINGS.graph_snapshot.count_drift_threshold = 0.10

_NOW = datetime(2026, 4, 22, 12, 0, 0, tzinfo=UTC)


def _make_breakdown() -> GraphBreakdown:
    """Return a minimal valid GraphBreakdown fixture."""
    return GraphBreakdown(
        database_name="default",
        generated_at=_NOW,
        stats=GraphStats(total_nodes=100, total_edges=50, total_sources=2),
        sources=[],
    )


def _make_staleness(*, generated_at: datetime, node_count: int = 100) -> SnapshotStalenessInfo:
    """Return a SnapshotStalenessInfo fixture."""
    return SnapshotStalenessInfo(
        generated_at=generated_at,
        node_count=node_count,
        edge_count=50,
    )


# ---------------------------------------------------------------------------
# Test 1: fresh snapshot — no enqueue
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fresh_snapshot_does_not_enqueue_refresh() -> None:
    """GET snapshot with fresh data does NOT enqueue a rebuild.

    Staleness info: generated_at=now, node_count=100.
    Live count: 100.
    Expected: enqueue_once NOT called; response is the breakdown.
    """
    breakdown = _make_breakdown()
    staleness = _make_staleness(generated_at=_NOW, node_count=100)

    svc = MagicMock(spec=GraphSnapshotFeatureService)
    svc.get_staleness_info.return_value = staleness
    svc.get_live_node_count.return_value = 100
    svc.get_current.return_value = breakdown

    with (
        patch(
            "chaoscypher_cortex.features.graph_snapshot.api.queue_client.enqueue_once",
            new_callable=AsyncMock,
        ) as mock_enqueue,
        patch(
            "chaoscypher_cortex.features.graph_snapshot.api.datetime",
        ) as mock_dt,
    ):
        mock_dt.now.return_value = _NOW

        result = await get_snapshot(
            _=_FAKE_USER,
            svc=svc,
            settings=_FAKE_SETTINGS,
        )

    assert isinstance(result, GraphBreakdown)
    assert result.database_name == "default"
    mock_enqueue.assert_not_called()


# ---------------------------------------------------------------------------
# Test 2: old snapshot — enqueue and still return stale data
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_old_snapshot_enqueues_refresh_and_returns_stale_data() -> None:
    """GET snapshot with age > 1 hour enqueues a rebuild but returns stale data.

    Staleness info: generated_at=2 hours ago, node_count=100.
    Live count: 100 (no drift — age alone triggers stale).
    Expected: enqueue_once called exactly once with trigger="stale";
              response is the stale breakdown (not 204).
    """
    two_hours_ago = _NOW - timedelta(hours=2)
    breakdown = _make_breakdown()
    staleness = _make_staleness(generated_at=two_hours_ago, node_count=100)

    svc = MagicMock(spec=GraphSnapshotFeatureService)
    svc.get_staleness_info.return_value = staleness
    svc.get_live_node_count.return_value = 100
    svc.get_current.return_value = breakdown

    with (
        patch(
            "chaoscypher_cortex.features.graph_snapshot.api.queue_client.enqueue_once",
            new_callable=AsyncMock,
            return_value="task-xyz",
        ) as mock_enqueue,
        patch(
            "chaoscypher_cortex.features.graph_snapshot.api.datetime",
        ) as mock_dt,
    ):
        mock_dt.now.return_value = _NOW

        result = await get_snapshot(
            _=_FAKE_USER,
            svc=svc,
            settings=_FAKE_SETTINGS,
        )

    assert isinstance(result, GraphBreakdown)
    assert result.database_name == "default"
    mock_enqueue.assert_awaited_once()
    call_kwargs = mock_enqueue.call_args.kwargs
    assert call_kwargs["metadata"]["trigger"] == "stale"


# ---------------------------------------------------------------------------
# Test 3: count drift — enqueue
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_count_drift_enqueues_refresh() -> None:
    """GET snapshot with 20% node drift enqueues a rebuild.

    Staleness info: generated_at=now, node_count=100.
    Live count: 120 (20% drift > 10% threshold).
    Expected: enqueue_once called with trigger="stale".
    """
    breakdown = _make_breakdown()
    staleness = _make_staleness(generated_at=_NOW, node_count=100)

    svc = MagicMock(spec=GraphSnapshotFeatureService)
    svc.get_staleness_info.return_value = staleness
    svc.get_live_node_count.return_value = 120
    svc.get_current.return_value = breakdown

    with (
        patch(
            "chaoscypher_cortex.features.graph_snapshot.api.queue_client.enqueue_once",
            new_callable=AsyncMock,
            return_value="task-abc",
        ) as mock_enqueue,
        patch(
            "chaoscypher_cortex.features.graph_snapshot.api.datetime",
        ) as mock_dt,
    ):
        mock_dt.now.return_value = _NOW

        result = await get_snapshot(
            _=_FAKE_USER,
            svc=svc,
            settings=_FAKE_SETTINGS,
        )

    assert isinstance(result, GraphBreakdown)
    mock_enqueue.assert_awaited_once()
    call_kwargs = mock_enqueue.call_args.kwargs
    assert call_kwargs["metadata"]["trigger"] == "stale"


# ---------------------------------------------------------------------------
# Test 4: no snapshot — enqueue initial build and return 204
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_snapshot_enqueues_initial_build() -> None:
    """GET when no snapshot exists enqueues initial build and returns 204.

    Staleness info: None (no snapshot row).
    Expected: enqueue_once called with trigger="no_snapshot"; response is 204.
    """
    svc = MagicMock(spec=GraphSnapshotFeatureService)
    svc.get_staleness_info.return_value = None

    with patch(
        "chaoscypher_cortex.features.graph_snapshot.api.queue_client.enqueue_once",
        new_callable=AsyncMock,
        return_value="task-new",
    ) as mock_enqueue:
        result = await get_snapshot(
            _=_FAKE_USER,
            svc=svc,
            settings=_FAKE_SETTINGS,
        )

    assert isinstance(result, Response)
    assert result.status_code == 204
    mock_enqueue.assert_awaited_once()
    call_kwargs = mock_enqueue.call_args.kwargs
    assert call_kwargs["metadata"]["trigger"] == "no_snapshot"


def test_live_node_count_uses_source_attributed_counter(monkeypatch) -> None:
    """The live side of the drift formula must measure the same rows as the
    persisted side.

    ``staleness.node_count`` is summed from ``count_nodes_per_source``, which
    drops rows whose ``source_id`` is NULL. Counting every node here instead
    made ``_is_stale`` subtract two different row sets, so one manual/legacy
    node pinned the snapshot permanently stale and every ``GET
    /graph/snapshot`` enqueued another whole-database rebuild that could
    never clear the drift.
    """
    from chaoscypher_core.adapters.sqlite.repos import graph_breakdown as gb

    calls: list[str] = []

    class _Repo:
        def __init__(self, _session) -> None:
            pass

        def count_all_nodes(self, database_name: str) -> int:
            calls.append("count_all_nodes")
            return 11

        def count_source_attributed_nodes(self, database_name: str) -> int:
            calls.append("count_source_attributed_nodes")
            return 7

    monkeypatch.setattr(gb, "GraphBreakdownQueryRepository", _Repo)

    adapter = MagicMock()
    adapter.session = MagicMock()
    service = GraphSnapshotFeatureService(adapter=adapter)

    assert service.get_live_node_count("default") == 7
    assert calls == ["count_source_attributed_nodes"]


# ---------------------------------------------------------------------------
# One build at a time: the dashboard asks again every 3 seconds
# ---------------------------------------------------------------------------


class _Dashboard:
    """An open dashboard asking for a database's missing snapshot, over a real queue client."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.valkey = aioredis.FakeRedis()
        self.queue = QueueClient()
        self.queue.client = cast("Valkey", self.valkey)
        self.queue._connected = True
        monkeypatch.setattr(
            "chaoscypher_cortex.features.graph_snapshot.api.queue_client", self.queue
        )

    async def ask(self, database: str = "default") -> None:
        svc = MagicMock(spec=GraphSnapshotFeatureService)
        svc.get_staleness_info.return_value = None
        settings = MagicMock(current_database=database)
        settings.priorities.background = 5
        await get_snapshot(_=_FAKE_USER, svc=svc, settings=settings)

    async def builds(self) -> list[str]:
        """Every build queued so far, newest first."""
        return [t.decode() for t in await self.valkey.lrange("queue:recent", 0, -1)]

    async def finish(self, task_id: str, status: str, *, success: bool = True) -> None:
        """What a worker leaves behind."""
        await self.valkey.set(f"queue:result:{task_id}", json.dumps({"success": success}))
        await self.valkey.hset(f"queue:task:{task_id}", "status", status)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["queued", "running"])
async def test_asking_again_does_not_queue_a_second_build(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    dashboard = _Dashboard(monkeypatch)
    await dashboard.ask()
    [build] = await dashboard.builds()
    await dashboard.valkey.hset(f"queue:task:{build}", "status", status)
    [slot] = await dashboard.valkey.keys("queue:once:*")
    await dashboard.valkey.expire(slot, 5)

    await asyncio.gather(*(dashboard.ask() for _ in range(5)))
    assert await dashboard.builds() == [build]
    assert await dashboard.valkey.ttl(slot) > 5  # a long build is held for as long as it runs

    await dashboard.ask("another")  # each database has its own
    assert len(await dashboard.builds()) == 2


@pytest.mark.asyncio
async def test_tabs_opened_together_queue_one_build(monkeypatch: pytest.MonkeyPatch) -> None:
    dashboard = _Dashboard(monkeypatch)
    await asyncio.gather(*(dashboard.ask() for _ in range(5)))
    assert len(await dashboard.builds()) == 1


@pytest.mark.asyncio
async def test_a_finished_build_lets_the_next_one_in(monkeypatch: pytest.MonkeyPatch) -> None:
    dashboard = _Dashboard(monkeypatch)
    await dashboard.ask()
    [first] = await dashboard.builds()
    await dashboard.finish(first, "completed")

    await asyncio.gather(*(dashboard.ask() for _ in range(5)))
    assert len(await dashboard.builds()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "success"), [("failed", False), ("completed", False)])
async def test_a_build_that_fails_is_not_tried_again_at_once(
    monkeypatch: pytest.MonkeyPatch, status: str, success: bool
) -> None:
    """The handler answers ``success: False`` when a build breaks; its task then reads completed."""
    dashboard = _Dashboard(monkeypatch)
    await dashboard.ask()
    [first] = await dashboard.builds()
    await dashboard.finish(first, status, success=success)

    await dashboard.ask()
    assert await dashboard.builds() == [first]

    [slot] = await dashboard.valkey.keys("queue:once:*")
    assert 0 < await dashboard.valkey.ttl(slot) <= 600
    await dashboard.valkey.delete(slot)  # the pause is over
    await dashboard.ask()
    assert len(await dashboard.builds()) == 2


@pytest.mark.asyncio
async def test_a_build_that_could_not_be_queued_is_queued_on_the_next_ask(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(monkeypatch)
    dashboard.queue._max_pending_queue_depth = 0
    await dashboard.ask()
    assert await dashboard.builds() == []

    dashboard.queue._max_pending_queue_depth = 10
    await dashboard.ask()
    assert len(await dashboard.builds()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("taken_over", [False, True], ids=["first", "after another build"])
async def test_a_claim_is_short_until_its_build_is_queued(
    monkeypatch: pytest.MonkeyPatch, taken_over: bool
) -> None:
    """A process that dies between claiming and queueing holds builds back for seconds only."""
    dashboard = _Dashboard(monkeypatch)
    if taken_over:
        await dashboard.ask()
        [first] = await dashboard.builds()
        await dashboard.finish(first, "completed")
    claims: list[tuple[bytes, int]] = []
    enqueue = dashboard.queue.enqueue

    async def _look(*args: object, **kwargs: object) -> str:
        [slot] = await dashboard.valkey.keys("queue:once:*")
        claims.append((await dashboard.valkey.get(slot), await dashboard.valkey.ttl(slot)))
        return await enqueue(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(dashboard.queue, "enqueue", _look)
    await dashboard.ask()

    [(claim, seconds)] = claims
    assert claim.startswith(b"claim:")
    assert 0 < seconds <= 30
    [slot] = await dashboard.valkey.keys("queue:once:*")
    assert await dashboard.valkey.ttl(slot) > 30


@pytest.mark.asyncio
async def test_a_taken_over_slot_does_not_run_out_while_the_build_is_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dashboard = _Dashboard(monkeypatch)
    await dashboard.ask()
    [first] = await dashboard.builds()
    await dashboard.finish(first, "completed")
    [slot] = await dashboard.valkey.keys("queue:once:*")
    await dashboard.valkey.expire(slot, 1)  # nearly run out
    enqueue = dashboard.queue.enqueue

    async def _slow(*args: object, **kwargs: object) -> str:
        await asyncio.sleep(1.2)
        return await enqueue(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(dashboard.queue, "enqueue", _slow)

    async def _ask_later() -> None:
        await asyncio.sleep(1.1)
        await dashboard.ask()

    await asyncio.gather(dashboard.ask(), _ask_later())
    assert len(await dashboard.builds()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["queued", "running"])
async def test_a_build_outlives_its_slot(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    """Nobody asked for a while, so the slot ran out; the build put off meanwhile still counts."""
    dashboard = _Dashboard(monkeypatch)
    await dashboard.ask()
    [build] = await dashboard.builds()
    await dashboard.valkey.hset(f"queue:task:{build}", "status", status)
    [slot] = await dashboard.valkey.keys("queue:once:*")
    await dashboard.valkey.delete(slot)

    await dashboard.ask()
    assert await dashboard.builds() == [build]
    assert await dashboard.valkey.get(slot) == build.encode()  # held again, so not looked up again

    await dashboard.valkey.delete(slot)
    await dashboard.ask("another")  # one database's build is not another's
    assert len(await dashboard.builds()) == 2
