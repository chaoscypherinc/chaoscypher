# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A worker whose database is put back to an older schema stops, is run again, and waits."""

from __future__ import annotations

import asyncio
import signal
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.database.migrations.state import UpgradeState
from chaoscypher_core.queue.worker import QueueWorker
from chaoscypher_core.testing.waiting import until
from chaoscypher_neuron import worker as worker_mod


@pytest.mark.asyncio
async def test_the_worker_stops_once_its_database_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read that fails does not end the watch, and a database switch is followed."""
    ctx = {"current_database": "one"}
    seen: list[str] = []

    def state_of(db_path: str) -> UpgradeState:
        seen.append(db_path)
        if len(seen) == 1:
            msg = "database is locked"
            raise RuntimeError(msg)
        if len(seen) == 2:
            ctx["current_database"] = "two"
            return UpgradeState(ready=True)
        return UpgradeState(ready=False, put_back=True)

    monkeypatch.setattr("chaoscypher_core.database.engine.get_db_path", lambda name: name)
    monkeypatch.setattr("chaoscypher_core.database.migrations.gate.serving_state", state_of)
    monkeypatch.setattr(
        worker_mod,
        "get_settings",
        lambda: SimpleNamespace(intervals=SimpleNamespace(upgrade_poll_seconds=0)),
    )
    queue_worker = MagicMock()

    await worker_mod._stop_when_blocked(ctx, queue_worker)

    assert seen == ["one", "one", "two", "two"]
    queue_worker.request_shutdown.assert_called_once_with()


@pytest.mark.asyncio
async def test_a_blocked_worker_is_run_again_and_a_shutdown_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It used to exit, which left a worker started by hand gone after a rollback."""
    runs = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(worker_mod, "run_worker", runs)
    await worker_mod._run_worker_with_circuit_breaker()
    assert runs.await_count == 2


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="asyncio has no signal handlers there")
async def test_a_waiting_worker_can_still_be_stopped() -> None:
    """The finished run's handler would swallow SIGTERM while the next one waits at the gate."""
    worker = QueueWorker(client=MagicMock(), queues_config={}, handlers={})
    worker._install_signal_handlers()
    # A signal while the worker already stops for the block still ends the process.
    signal.raise_signal(signal.SIGTERM)
    await until(lambda: worker.signalled)
    worker.release_signal_handlers()
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    assert signal.getsignal(signal.SIGINT) == signal.default_int_handler


@pytest.mark.asyncio
async def test_a_setup_that_fails_half_way_leaves_nothing_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each retry of the circuit breaker started another listener and trigger loop."""
    tasks: list[asyncio.Task[None]] = []
    adapter = MagicMock(spec=worker_mod.SqliteAdapter)
    dispatcher, disconnect = AsyncMock(), AsyncMock()

    def forever() -> asyncio.Task[None]:
        tasks.append(asyncio.create_task(asyncio.sleep(3600)))
        return tasks[-1]

    async def start(ctx: dict[str, object], loops: list[asyncio.Task[None] | None]) -> None:
        ctx["settings"] = SimpleNamespace(timeouts=SimpleNamespace(settings_listener_shutdown=1))
        ctx["storage_adapter"] = adapter
        ctx["trigger_dispatchers"] = {"one": dispatcher}
        ctx["settings_listener_task"] = forever()
        loops.extend([forever(), None])
        msg = "recovery took too long"
        raise RuntimeError(msg)

    monkeypatch.setattr(worker_mod, "_start_worker", start)
    monkeypatch.setattr(worker_mod.queue_client, "disconnect", disconnect)

    with pytest.raises(RuntimeError, match="recovery took too long"):
        await worker_mod.run_worker()

    assert [task.cancelled() for task in tasks] == [True, True]
    dispatcher.finish.assert_awaited_once()
    dispatcher.stop.assert_awaited_once()
    adapter.disconnect.assert_called_once()
    disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_blocked_database_gets_no_more_trigger_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It waits for an upgrade: nothing may be written to it."""
    dispatcher = AsyncMock()

    async def start(ctx: dict[str, object], _loops: object) -> tuple[Any, asyncio.Task[None]]:
        ctx["trigger_dispatchers"] = {"one": dispatcher}
        gate = asyncio.create_task(asyncio.sleep(0))
        await gate
        return QueueWorker(client=MagicMock(), queues_config={}, handlers={}), gate

    monkeypatch.setattr(QueueWorker, "run", AsyncMock())
    monkeypatch.setattr(worker_mod, "_start_worker", start)
    monkeypatch.setattr(worker_mod.queue_client, "disconnect", AsyncMock())

    assert await worker_mod.run_worker() is True
    dispatcher.finish.assert_not_awaited()
    dispatcher.stop.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="asyncio has no signal handlers there")
@pytest.mark.parametrize("told_to_end", [False, True])
async def test_a_failed_worker_does_not_keep_the_signals(
    monkeypatch: pytest.MonkeyPatch, told_to_end: bool
) -> None:
    """The circuit breaker waits, then runs the next one: a SIGTERM went to the old one."""
    worker = QueueWorker(client=MagicMock(), queues_config={}, handlers={})
    gate = asyncio.create_task(asyncio.sleep(3600))

    async def run() -> None:
        worker._install_signal_handlers()
        if told_to_end:
            signal.raise_signal(signal.SIGTERM)
            await asyncio.sleep(0.05)
        msg = "valkey went away"
        raise ConnectionError(msg)

    monkeypatch.setattr(worker, "run", run)
    monkeypatch.setattr(worker_mod, "_start_worker", AsyncMock(return_value=(worker, gate)))
    monkeypatch.setattr(worker_mod, "_release_worker", AsyncMock())
    try:
        if told_to_end:
            assert await worker_mod.run_worker() is False
        else:
            with pytest.raises(ConnectionError):
                await worker_mod.run_worker()
            assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
            assert signal.getsignal(signal.SIGINT) == signal.default_int_handler
    finally:
        worker.release_signal_handlers()
        gate.cancel()
