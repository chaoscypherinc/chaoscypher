# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Behavioral coverage for the ``queue/worker.py`` poll/process loop.

The sibling ``test_worker_helpers_coverage.py`` covers the discrete extracted
helpers (retry/backoff, payload-version gate, health publish, reconcile guards).
This file targets the remaining large uncovered regions — the parts the helper
test deliberately did NOT drive:

- ``_process_task`` — the full single-task dispatch: hash-missing early return,
  missing-handler terminal fail, successful handler dispatch (bare-SREM cleanup
  path AND queue_client atomic-complete + heartbeat path), TimeoutError with a
  retry budget vs. terminal, transient-Exception retry scheduling, transient
  terminal TTL application, and CancelledError marking + re-raise.
- ``_poll_queue`` — empty-pop sleep+continue, retry_after-not-elapsed re-add,
  and the happy path that spawns a processing task; plus the
  semaphore-acquire-timeout continue and the exception branch.
- ``_install_signal_handlers`` — the add_signal_handler path and the
  NotImplementedError fallback to ``signal.signal``.
- ``run`` — end-to-end with an immediate shutdown flag so pollers exit at once.

Construction mirrors the sibling fake-Valkey recording-AsyncMock pattern; helper
definitions are copied locally (no cross-test imports).
"""

from __future__ import annotations

import asyncio
import json
from itertools import count
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.constants import QUEUE_OPERATIONS
from chaoscypher_core.queue.client import GUARDED_OK
from chaoscypher_core.queue.worker import QueueWorker


# ---------------------------------------------------------------------------
# Helpers (copied locally — no sibling-test imports)
# ---------------------------------------------------------------------------


def _make_valkey() -> MagicMock:
    """Build a recording fake async Valkey client for the worker."""
    valkey = MagicMock()
    valkey.hset = AsyncMock(return_value=1)
    valkey.hget = AsyncMock(return_value=b"50")
    valkey.hgetall = AsyncMock(return_value={})
    valkey.hincrby = AsyncMock(return_value=1)
    valkey.zadd = AsyncMock(return_value=1)
    valkey.register_script = MagicMock(return_value=AsyncMock(return_value=None))
    # Pending-ZSET seq counter (queue FIFO tiebreaker, 2026-08-15) — QueueWorker
    # ._retry_task draws a fresh seq per retry re-add.
    valkey.incr = AsyncMock(side_effect=lambda _key, _c=count(1): next(_c))
    valkey.setex = AsyncMock(return_value=True)
    valkey.persist = AsyncMock(return_value=True)
    valkey.sadd = AsyncMock(return_value=1)
    valkey.srem = AsyncMock(return_value=1)
    valkey.scard = AsyncMock(return_value=0)
    valkey.zcard = AsyncMock(return_value=0)
    valkey.expire = AsyncMock(return_value=True)
    valkey.delete = AsyncMock(return_value=1)
    return valkey


def _task_hash(
    *,
    operation: str = "test_op",
    attempts: str = "0",
    data: dict[str, Any] | None = None,
) -> dict[bytes, bytes]:
    """Build a decoded-bytes task hash as hgetall would return it."""
    return {
        b"operation": operation.encode(),
        b"data": json.dumps(data or {}).encode(),
        b"metadata": b"{}",
        b"result_ttl": b"3600",
        b"attempts": attempts.encode(),
        b"payload_version": b"1",
        b"priority": b"50",
    }


def _make_worker(
    *,
    queue_client: Any = None,
    handlers: dict[str, dict[str, Any]] | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[QueueWorker, MagicMock]:
    """Construct a QueueWorker over a fake Valkey backend."""
    valkey = _make_valkey()
    worker = QueueWorker(
        client=valkey,
        queues_config={
            QUEUE_OPERATIONS: config or {"concurrency": 1, "max_tries": 3, "timeout": 60},
        },
        handlers=handlers or {QUEUE_OPERATIONS: {"test_op": AsyncMock(return_value="ok")}},
        queue_client=queue_client,
        poll_interval=0.0,
        semaphore_acquire_timeout=0.01,
        poller_error_delay=0.0,
    )
    return worker, valkey


def _config() -> dict[str, Any]:
    """Standard queue config used by _process_task tests."""
    return {"concurrency": 1, "max_tries": 3, "timeout": 60}


# ---------------------------------------------------------------------------
# _process_task — early returns
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_task_hash_missing_returns_none() -> None:
    """A missing task hash logs a warning and returns None (bare-SREM cleanup)."""
    worker, valkey = _make_worker()
    valkey.hgetall = AsyncMock(return_value={})  # empty hash

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-miss", QUEUE_OPERATIONS, _config(), sem)

    assert result is None
    # finally: bare SREM cleanup ran.
    valkey.srem.assert_awaited_with(f"queue:{QUEUE_OPERATIONS}:running", "t-miss")


@pytest.mark.asyncio
async def test_process_task_no_handler_marks_terminal() -> None:
    """An unregistered operation marks the task failed terminally and returns None."""
    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {}})  # no handlers
    valkey.hgetall = AsyncMock(return_value=_task_hash(operation="unknown_op"))

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-nohandler", QUEUE_OPERATIONS, _config(), sem)

    assert result is None
    # Terminal-fail bare HSET wrote status=failed with the no-handler error.
    failed = [
        c
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("status") == "failed"
    ]
    assert failed
    assert "No handler registered" in failed[0].kwargs["mapping"]["error"]


@pytest.mark.asyncio
async def test_process_task_pre_dispatch_failure_marks_failed_not_lost() -> None:
    """A raise before handler dispatch marks the task failed instead of losing it.

    Malformed ``data`` JSON raises between the outer try and the
    handler-dispatch try. Previously that exception escaped the coroutine
    (no outer except), the finally SREM'd the task out of the running set,
    and the hash still read ``status="queued"`` — in neither pending nor
    running, invisible to every recovery layer. The outer except arm must
    swallow it and write a terminal failed status.
    """
    worker, valkey = _make_worker()
    bad_hash = _task_hash()
    bad_hash[b"data"] = b"{not json"
    valkey.hgetall = AsyncMock(return_value=bad_hash)

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-badjson", QUEUE_OPERATIONS, _config(), sem)

    assert result is None  # no exception escaped
    failed = [
        c
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("status") == "failed"
    ]
    assert failed
    mapping = failed[0].kwargs["mapping"]
    assert mapping["error_type"] == "permanent"
    assert "Task processing error" in mapping["error"]
    # finally cleanup still ran.
    valkey.srem.assert_awaited_with(f"queue:{QUEUE_OPERATIONS}:running", "t-badjson")


@pytest.mark.asyncio
async def test_process_task_mark_failed_write_failure_is_contained() -> None:
    """If even the failed-status write raises, _process_task still returns."""
    worker, valkey = _make_worker()
    bad_hash = _task_hash()
    bad_hash[b"data"] = b"{not json"
    valkey.hgetall = AsyncMock(return_value=bad_hash)
    valkey.hset = AsyncMock(side_effect=ConnectionError("valkey gone"))

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-badjson2", QUEUE_OPERATIONS, _config(), sem)

    assert result is None


@pytest.mark.asyncio
async def test_poll_queue_done_callback_retrieves_task_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The poller's done-callback runs log_task_exception on the spawned task.

    Drives one real poll iteration with a ``_process_task`` that raises, and
    asserts the callback handed the finished task to ``log_task_exception``
    (which retrieves the exception, so it is never unobserved) and dropped it
    from the active-tasks registry.
    """
    import chaoscypher_core.queue.worker as worker_mod

    worker, _valkey = _make_worker()
    worker._claim_script = AsyncMock(return_value=b"t-boom")

    logged: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(worker_mod, "log_task_exception", logged.append)

    async def _raising_process(_task_id: str, *_a: Any, **_k: Any) -> None:
        worker._running = False
        raise RuntimeError("escaped")

    worker._process_task = _raising_process  # type: ignore[method-assign]
    worker._running = True

    async def _stop_sleep(_secs: float) -> None:
        worker._running = False

    monkeypatch.setattr(worker_mod.asyncio, "sleep", _stop_sleep)
    await worker._poll_queue(QUEUE_OPERATIONS, _config())
    monkeypatch.undo()
    await asyncio.sleep(0)  # let the spawned task finish and callbacks fire
    await asyncio.sleep(0)

    assert len(logged) == 1
    assert logged[0].done()
    assert isinstance(logged[0].exception(), RuntimeError)
    assert "t-boom" not in worker._active_tasks


# ---------------------------------------------------------------------------
# _process_task — successful dispatch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_task_success_bare_cleanup() -> None:
    """A handler that succeeds returns its result; bare-SREM cleanup runs (no qc)."""
    handler = AsyncMock(return_value="handler-result")
    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": handler}})
    valkey.hgetall = AsyncMock(return_value=_task_hash())

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-ok", QUEUE_OPERATIONS, _config(), sem)

    assert result == "handler-result"
    handler.assert_awaited_once()
    # attempts incremented + status=running written + SREM cleanup.
    valkey.hincrby.assert_any_await("queue:task:t-ok", "attempts", 1)
    valkey.srem.assert_awaited_with(f"queue:{QUEUE_OPERATIONS}:running", "t-ok")
    # Semaphore released in finally.
    assert sem.locked() is False


@pytest.mark.asyncio
async def test_process_task_success_with_queue_client_atomic_path() -> None:
    """With a queue_client, the heartbeat + atomic-complete path is exercised."""
    handler = AsyncMock(return_value="ok")
    qc = MagicMock()
    qc.set_heartbeat = AsyncMock(return_value=None)
    qc.refresh_heartbeat = AsyncMock(return_value=None)
    qc.complete_task_atomic = AsyncMock(return_value=None)
    qc.failed_result_ttl = 1209600
    qc.get_transient_retry_policy = MagicMock(return_value=True)
    qc.guarded_status_write = AsyncMock(return_value=GUARDED_OK)
    qc.is_task_cancelled = AsyncMock(return_value=False)

    worker, valkey = _make_worker(
        handlers={QUEUE_OPERATIONS: {"test_op": handler}}, queue_client=qc
    )
    # Heartbeat refresh interval long enough that no refresh fires during the test.
    worker._heartbeat_refresh_interval_seconds = 60
    valkey.hgetall = AsyncMock(return_value=_task_hash())

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-qc", QUEUE_OPERATIONS, _config(), sem)

    assert result == "ok"
    qc.set_heartbeat.assert_awaited_once()
    qc.complete_task_atomic.assert_awaited_once_with(QUEUE_OPERATIONS, "t-qc")
    # Running claim went through the guarded CAS write, not a bare HSET.
    qc.guarded_status_write.assert_awaited_once()
    claim = qc.guarded_status_write.await_args
    assert claim.args == ("t-qc",)
    assert claim.kwargs["new_status"] == "running"
    assert claim.kwargs["allowed_from"] == ("queued",)
    assert "started_at" in claim.kwargs["extra_fields"]
    # bare SREM NOT used when qc present.
    valkey.srem.assert_not_awaited()


@pytest.mark.asyncio
async def test_process_task_cancelled_at_claim_skips_handler() -> None:
    """A cancel landing in the ZPOPMAX→dispatch window refuses the claim.

    The guarded running-write loses its CAS (task hash already reads
    ``cancelled``), so the handler must never run and no ``running`` or
    ``completed`` write may overwrite the cancellation.
    """
    handler = AsyncMock(return_value="should-not-run")
    qc = MagicMock()
    qc.set_heartbeat = AsyncMock(return_value=None)
    qc.refresh_heartbeat = AsyncMock(return_value=None)
    qc.complete_task_atomic = AsyncMock(return_value=None)
    qc.failed_result_ttl = 1209600
    qc.get_transient_retry_policy = MagicMock(return_value=True)
    # CAS lost: guarded write reports the task's current status (cancelled).
    qc.guarded_status_write = AsyncMock(return_value="cancelled")

    worker, valkey = _make_worker(
        handlers={QUEUE_OPERATIONS: {"test_op": handler}}, queue_client=qc
    )
    worker._heartbeat_refresh_interval_seconds = 60
    valkey.hgetall = AsyncMock(return_value={**_task_hash(), b"status": b"cancelled"})

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-cancelled", QUEUE_OPERATIONS, _config(), sem)

    assert result is None
    handler.assert_not_awaited()
    # No status write ever touched the hash (the cancellation survives).
    status_writes = [
        c for c in valkey.hset.call_args_list if "status" in c.kwargs.get("mapping", {})
    ]
    assert status_writes == []
    # finally cleanup still ran: atomic complete + semaphore released.
    qc.complete_task_atomic.assert_awaited_once_with(QUEUE_OPERATIONS, "t-cancelled")
    assert sem.locked() is False


@pytest.mark.asyncio
async def test_process_task_duplicate_leaves_the_running_tasks_entry() -> None:
    """A second copy of a running task ends without touching that run's bookkeeping.

    Removing the set entry and the heartbeat made the live run look dead, so
    the reconciler queued it a third time.
    """
    handler = AsyncMock(return_value="should-not-run")
    qc = MagicMock()
    qc.set_heartbeat = AsyncMock(return_value=None)
    qc.refresh_heartbeat = AsyncMock(return_value=None)
    qc.complete_task_atomic = AsyncMock(return_value=None)
    qc.guarded_status_write = AsyncMock(return_value="running")

    worker, valkey = _make_worker(
        handlers={QUEUE_OPERATIONS: {"test_op": handler}}, queue_client=qc
    )
    worker._heartbeat_refresh_interval_seconds = 60
    valkey.hgetall = AsyncMock(return_value={**_task_hash(), b"status": b"running"})

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    assert await worker._process_task("t-twice", QUEUE_OPERATIONS, _config(), sem) is None

    handler.assert_not_awaited()
    qc.complete_task_atomic.assert_not_awaited()
    valkey.srem.assert_not_called()
    assert sem.locked() is False


@pytest.mark.asyncio
async def test_process_task_queued_claim_still_dispatches() -> None:
    """A normal queued→running claim wins the guarded CAS and dispatches."""
    handler = AsyncMock(return_value="ok")
    qc = MagicMock()
    qc.set_heartbeat = AsyncMock(return_value=None)
    qc.refresh_heartbeat = AsyncMock(return_value=None)
    qc.complete_task_atomic = AsyncMock(return_value=None)
    qc.failed_result_ttl = 1209600
    qc.get_transient_retry_policy = MagicMock(return_value=True)
    qc.guarded_status_write = AsyncMock(return_value=GUARDED_OK)
    qc.is_task_cancelled = AsyncMock(return_value=False)

    worker, valkey = _make_worker(
        handlers={QUEUE_OPERATIONS: {"test_op": handler}}, queue_client=qc
    )
    worker._heartbeat_refresh_interval_seconds = 60
    valkey.hgetall = AsyncMock(return_value={**_task_hash(), b"status": b"queued"})

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-queued", QUEUE_OPERATIONS, _config(), sem)

    assert result == "ok"
    handler.assert_awaited_once()
    qc.guarded_status_write.assert_awaited_once()


# ---------------------------------------------------------------------------
# _process_task — timeout
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_task_timeout_schedules_retry() -> None:
    """A handler timeout with retry budget left schedules a retry after release."""

    async def _slow(*_a: Any, **_k: Any) -> None:
        await asyncio.sleep(10)

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": _slow}})
    valkey.hgetall = AsyncMock(return_value=_task_hash(attempts="0"))

    # timeout=0 forces an immediate TimeoutError from asyncio.wait_for.
    cfg = {"concurrency": 1, "max_tries": 3, "timeout": 0}
    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-timeout", QUEUE_OPERATIONS, cfg, sem)

    assert result is None
    # will_retry True -> failed_fields HSET (not terminal mark) then retry re-add.
    failed = [
        c
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("error_type") == "transient"
    ]
    assert failed
    # _retry_task re-added the task to pending.
    assert valkey.zadd.await_count >= 1


@pytest.mark.asyncio
async def test_process_task_timeout_terminal_on_last_attempt() -> None:
    """A timeout on the final attempt is terminal (no retry, no re-add)."""

    async def _slow(*_a: Any, **_k: Any) -> None:
        await asyncio.sleep(10)

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": _slow}})
    # attempts=2, max_tries=3 -> attempts+1 == max_tries -> terminal.
    valkey.hgetall = AsyncMock(return_value=_task_hash(attempts="2"))

    cfg = {"concurrency": 1, "max_tries": 3, "timeout": 0}
    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-timeout-last", QUEUE_OPERATIONS, cfg, sem)

    assert result is None
    # No retry re-add to pending (only no zadd from _retry_task).
    assert valkey.zadd.await_count == 0


# ---------------------------------------------------------------------------
# _process_task — exception (transient/permanent)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_task_transient_exception_retries() -> None:
    """A transient handler exception with budget left schedules a retry."""

    async def _boom(*_a: Any, **_k: Any) -> None:
        raise ConnectionError("transient network blip")

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": _boom}})
    valkey.hgetall = AsyncMock(return_value=_task_hash(attempts="0"))

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-transient", QUEUE_OPERATIONS, _config(), sem)

    assert result is None
    # _retry_task re-added the task to pending.
    assert valkey.zadd.await_count >= 1


@pytest.mark.asyncio
async def test_process_task_transient_terminal_applies_ttl() -> None:
    """A transient exception with NO budget left applies the dead-letter TTL (qc path)."""

    async def _boom(*_a: Any, **_k: Any) -> None:
        raise ConnectionError("transient blip")

    qc = MagicMock()
    qc.set_heartbeat = AsyncMock(return_value=None)
    qc.refresh_heartbeat = AsyncMock(return_value=None)
    qc.complete_task_atomic = AsyncMock(return_value=None)
    qc.failed_result_ttl = 1209600
    qc.get_transient_retry_policy = MagicMock(return_value=True)
    qc.guarded_status_write = AsyncMock(return_value=GUARDED_OK)
    qc.is_task_cancelled = AsyncMock(return_value=False)

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": _boom}}, queue_client=qc)
    worker._heartbeat_refresh_interval_seconds = 60
    # attempts=2, max_tries=3 -> no retry budget -> terminal transient.
    valkey.hgetall = AsyncMock(return_value=_task_hash(attempts="2"))

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-term", QUEUE_OPERATIONS, _config(), sem)

    assert result is None
    # Dead-letter retention TTL applied on the task hash.
    valkey.expire.assert_any_await("queue:task:t-term", qc.failed_result_ttl)


@pytest.mark.asyncio
async def test_process_task_cancelled_marks_and_reraises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CancelledError escaping handler dispatch marks status=cancelled and re-raises.

    Patches the module-level ``_execute_handler`` to raise CancelledError
    directly so the worker's OWN cancelled branch is driven in isolation
    (mirrors a task cancelled by the drain/shutdown path). The real
    ``_execute_handler`` re-raises CancelledError after recording the
    cancellation — see the in-handler timeout test below.
    """
    import chaoscypher_core.queue.worker as worker_mod

    async def _raise_cancel(*_a: Any, **_k: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(worker_mod, "_execute_handler", _raise_cancel)

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": AsyncMock()}})
    valkey.hgetall = AsyncMock(return_value=_task_hash())

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    with pytest.raises(asyncio.CancelledError):
        await worker._process_task("t-cancel", QUEUE_OPERATIONS, _config(), sem)

    cancelled = [
        c
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("status") == "cancelled"
    ]
    assert cancelled


@pytest.mark.asyncio
async def test_process_task_in_handler_timeout_hits_timeout_branch_not_completed() -> None:
    """A timeout delivered mid-handler reaches the TimeoutError retry branch.

    Regression test for the swallowed-cancellation bug: on Python 3.12+ the
    ``wait_for`` timeout cancels the current task, so the CancelledError
    lands inside ``_execute_handler``'s handler await. When that except
    branch returned a normal dict instead of re-raising, ``wait_for``
    returned it as a *success* — the timed-out task was recorded as a
    cancelled completion and never retried. A nonzero timeout (unlike the
    ``timeout=0`` tests above) is what drives the in-handler delivery path.
    """

    async def _slow(*_a: Any, **_k: Any) -> None:
        await asyncio.sleep(10)

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": _slow}})
    valkey.hgetall = AsyncMock(return_value=_task_hash(attempts="0"))

    cfg = {"concurrency": 1, "max_tries": 3, "timeout": 0.05}
    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-inflight-timeout", QUEUE_OPERATIONS, cfg, sem)

    assert result is None
    # The TimeoutError branch wrote transient failed fields...
    failed = [
        c
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("error_type") == "transient"
    ]
    assert failed
    # ...and scheduled a retry.
    assert valkey.zadd.await_count >= 1
    # The task was NOT recorded as a successful completion.
    completed = [
        c
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("status") == "completed"
    ]
    assert not completed
    assert sem.locked() is False


@pytest.mark.asyncio
async def test_execute_handler_reraises_genuine_cancel_after_marking() -> None:
    """_execute_handler marks the hash cancelled then RE-RAISES CancelledError."""
    from chaoscypher_core.queue.service import _execute_handler

    valkey = _make_valkey()
    started = asyncio.Event()

    async def _handler(*_a: Any, **_k: Any) -> None:
        started.set()
        await asyncio.sleep(10)

    exec_task = asyncio.create_task(
        _execute_handler(
            _handler,
            "t-genuine-cancel",
            QUEUE_OPERATIONS,
            "test_op",
            {},
            {},
            3600,
            valkey,
        )
    )
    await asyncio.wait_for(started.wait(), 5)
    exec_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await exec_task

    cancelled = [
        c
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("status") == "cancelled"
    ]
    assert cancelled


# ---------------------------------------------------------------------------
# _process_task — cleanup-failure exception safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_task_ack_failure_still_releases_semaphore_and_retries() -> None:
    """A failing completion ack must not leak the semaphore slot or drop the retry.

    Regression test: ``complete_task_atomic`` raising in the finally block
    used to abort cleanup mid-way — the semaphore was never released (a
    permanent stall on the LLM queue, concurrency=1) and the scheduled
    retry never ran.
    """

    async def _boom(*_a: Any, **_k: Any) -> None:
        raise ConnectionError("transient blip")

    qc = MagicMock()
    qc.set_heartbeat = AsyncMock(return_value=None)
    qc.refresh_heartbeat = AsyncMock(return_value=None)
    qc.complete_task_atomic = AsyncMock(side_effect=ConnectionError("valkey down"))
    qc.failed_result_ttl = 1209600
    qc.get_transient_retry_policy = MagicMock(return_value=True)
    qc.guarded_status_write = AsyncMock(return_value=GUARDED_OK)
    qc.is_task_cancelled = AsyncMock(return_value=False)

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": _boom}}, queue_client=qc)
    worker._heartbeat_refresh_interval_seconds = 60
    valkey.hgetall = AsyncMock(return_value=_task_hash(attempts="0"))

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    result = await worker._process_task("t-ack-fail", QUEUE_OPERATIONS, _config(), sem)

    assert result is None
    qc.complete_task_atomic.assert_awaited_once()
    # Semaphore released despite the ack failure.
    assert sem.locked() is False
    # Retry still scheduled (transient error with budget left).
    assert valkey.zadd.await_count >= 1


@pytest.mark.asyncio
async def test_process_task_retry_schedule_failure_is_contained() -> None:
    """A failing _retry_task zadd is logged, not raised out of the finally."""

    async def _boom(*_a: Any, **_k: Any) -> None:
        raise ConnectionError("transient blip")

    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": _boom}})
    valkey.hgetall = AsyncMock(return_value=_task_hash(attempts="0"))
    valkey.zadd = AsyncMock(side_effect=ConnectionError("valkey down"))

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    # Must not raise despite the zadd failure inside retry scheduling.
    result = await worker._process_task("t-retry-fail", QUEUE_OPERATIONS, _config(), sem)

    assert result is None
    assert sem.locked() is False


# ---------------------------------------------------------------------------
# _poll_queue — single iterations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_poll_queue_empty_pop_sleeps_and_exits() -> None:
    """A claim that finds nothing releases the slot, sleeps, then the loop exits on _running."""
    worker, _valkey = _make_worker()
    worker._claim_script = claim = AsyncMock(return_value=None)

    # Flip _running to False after the first sleep so the loop exits.
    original_sleep = asyncio.sleep

    async def _sleep_then_stop(_secs: float) -> None:
        worker._running = False
        await original_sleep(0)

    import chaoscypher_core.queue.worker as worker_mod

    worker._running = True
    orig = worker_mod.asyncio.sleep
    worker_mod.asyncio.sleep = _sleep_then_stop
    try:
        await worker._poll_queue(QUEUE_OPERATIONS, _config())
    finally:
        worker_mod.asyncio.sleep = orig

    claim.assert_awaited()


@pytest.mark.asyncio
async def test_poll_queue_spawns_processing_task() -> None:
    """A ready popped task spawns a processing task and registers it as active."""
    handler = AsyncMock(return_value="ok")
    worker, valkey = _make_worker(handlers={QUEUE_OPERATIONS: {"test_op": handler}})
    worker._claim_script = AsyncMock(return_value=b"t-ready")
    valkey.hgetall = AsyncMock(return_value=_task_hash())

    import chaoscypher_core.queue.worker as worker_mod

    spawned: list[str] = []

    async def _stop_after_spawn(_secs: float) -> None:
        worker._running = False

    # Stop the loop right after the first poll iteration creates a task.
    worker._running = True

    async def _fake_process(task_id: str, *_a: Any, **_k: Any) -> None:
        spawned.append(task_id)
        worker._running = False

    worker._process_task = _fake_process  # type: ignore[method-assign]

    orig = worker_mod.asyncio.sleep
    worker_mod.asyncio.sleep = _stop_after_spawn
    try:
        await worker._poll_queue(QUEUE_OPERATIONS, _config())
        # Allow the spawned task to run.
        await asyncio.sleep(0)
    finally:
        worker_mod.asyncio.sleep = orig

    assert spawned == ["t-ready"]


@pytest.mark.asyncio
async def test_poll_queue_exception_branch_logs_and_delays() -> None:
    """An exception inside the poll body is logged and the loop pauses then exits."""
    worker, _valkey = _make_worker()
    # the claim raises -> exception branch.
    worker._claim_script = claim = AsyncMock(side_effect=RuntimeError("valkey error"))

    import chaoscypher_core.queue.worker as worker_mod

    async def _stop(_secs: float) -> None:
        worker._running = False

    worker._running = True
    orig = worker_mod.asyncio.sleep
    worker_mod.asyncio.sleep = _stop
    try:
        await worker._poll_queue(QUEUE_OPERATIONS, _config())
    finally:
        worker_mod.asyncio.sleep = orig

    claim.assert_awaited()


# ---------------------------------------------------------------------------
# _install_signal_handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_install_signal_handlers_uses_loop_handler() -> None:
    """When the loop supports add_signal_handler, it is used for SIGTERM/SIGINT."""
    worker, _ = _make_worker()
    loop = asyncio.get_running_loop()
    registered: list[Any] = []

    def _add(sig: Any, _cb: Any) -> None:
        registered.append(sig)

    orig = loop.add_signal_handler
    loop.add_signal_handler = _add  # type: ignore[method-assign]
    try:
        worker._install_signal_handlers()
    finally:
        loop.add_signal_handler = orig  # type: ignore[method-assign]

    import signal

    assert signal.SIGTERM in registered
    assert signal.SIGINT in registered


@pytest.mark.asyncio
async def test_install_signal_handlers_falls_back_to_signal_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When add_signal_handler raises NotImplementedError, fall back to signal.signal."""
    import signal as signal_mod

    worker, _ = _make_worker()
    loop = asyncio.get_running_loop()

    def _raise(_sig: Any, _cb: Any) -> None:
        raise NotImplementedError

    fallback: list[Any] = []

    def _fake_signal(sig: Any, _handler: Any) -> None:
        fallback.append(sig)

    orig = loop.add_signal_handler
    loop.add_signal_handler = _raise  # type: ignore[method-assign]
    monkeypatch.setattr(signal_mod, "signal", _fake_signal)
    try:
        worker._install_signal_handlers()
    finally:
        loop.add_signal_handler = orig  # type: ignore[method-assign]

    assert signal_mod.SIGTERM in fallback
    assert signal_mod.SIGINT in fallback


# ---------------------------------------------------------------------------
# run — end-to-end with immediate shutdown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_starts_and_stops_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """run() installs handlers, starts pollers/background tasks, and stops on flag."""
    worker, valkey = _make_worker()

    # Neutralise signal handler install (no real OS handlers in the test loop).
    monkeypatch.setattr(worker, "_install_signal_handlers", lambda: None)

    # Make the poller a no-op that exits immediately.
    async def _noop_poll(_q: str, _c: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(worker, "_poll_queue", _noop_poll)

    # Health publisher exits immediately.
    async def _noop_health() -> None:
        return None

    monkeypatch.setattr(worker, "_publish_health", _noop_health)

    # Flip _running off so the gather over pollers returns at once.
    worker._running = False

    await worker.run()

    # Only the health key goes on shutdown; the reconciler needs the running set.
    assert [c.args for c in valkey.delete.await_args_list] == [
        (f"queue:{QUEUE_OPERATIONS}:health",)
    ]


# ---------------------------------------------------------------------------
# _process_task — graceful shutdown must not lose crash-retryable work
# ---------------------------------------------------------------------------


def _shutdown_queue_client(
    *, retry_on_crash: bool = True, user_cancelled: bool = False
) -> MagicMock:
    """Queue client for the shutdown-cancel branch."""
    qc = MagicMock()
    qc.set_heartbeat = AsyncMock(return_value=None)
    qc.refresh_heartbeat = AsyncMock(return_value=None)
    qc.complete_task_atomic = AsyncMock(return_value=None)
    qc.failed_result_ttl = 1209600
    qc.get_transient_retry_policy = MagicMock(return_value=True)
    qc.get_retry_policy = MagicMock(return_value=retry_on_crash)
    qc.guarded_status_write = AsyncMock(return_value=GUARDED_OK)
    qc.is_task_cancelled = AsyncMock(return_value=user_cancelled)
    return qc


async def _drive_shutdown_cancel(
    monkeypatch: pytest.MonkeyPatch, qc: MagicMock, *, running: bool = False
) -> MagicMock:
    """Cancel a task mid-dispatch and return the fake Valkey for assertions."""
    import chaoscypher_core.queue.worker as worker_mod

    async def _raise_cancel(*_a: Any, **_k: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(worker_mod, "_execute_handler", _raise_cancel)

    worker, valkey = _make_worker(
        handlers={QUEUE_OPERATIONS: {"test_op": AsyncMock()}}, queue_client=qc
    )
    worker._heartbeat_refresh_interval_seconds = 60
    worker._running = running  # False == shutdown in progress
    valkey.hgetall = AsyncMock(return_value=_task_hash())

    sem = asyncio.Semaphore(1)
    await sem.acquire()
    with pytest.raises(asyncio.CancelledError):
        await worker._process_task("t-shutdown", QUEUE_OPERATIONS, _config(), sem)
    return valkey


def _statuses(valkey: MagicMock) -> list[str]:
    return [c.kwargs.get("mapping", {}).get("status") for c in valkey.hset.call_args_list]


@pytest.mark.asyncio
async def test_shutdown_cancel_requeues_crash_retryable_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A graceful restart must not lose work a SIGKILL would have recovered.

    The drain cancels stragglers, and the cancel arm used to write terminal
    ``cancelled`` — the one status ``requeue_atomic.lua`` and ``retry_task``
    both refuse. So a ``retry_on_crash=True`` operation (export_graph,
    execute_workflow, ...) was permanently lost on a clean restart while a
    hard kill left it in the running set for the reconciler to requeue.

    It must instead be marked transiently failed and rescheduled.
    """
    qc = _shutdown_queue_client()
    valkey = await _drive_shutdown_cancel(monkeypatch, qc)

    assert "cancelled" not in _statuses(valkey), "task was marked terminally cancelled"
    assert "failed" in _statuses(valkey)
    failed = next(
        c.kwargs["mapping"]
        for c in valkey.hset.call_args_list
        if c.kwargs.get("mapping", {}).get("status") == "failed"
    )
    assert failed["error_type"] == "transient"
    # The retry actually got scheduled through the canonical requeue path.
    requeued = qc.guarded_status_write.await_args_list
    assert any(c.kwargs.get("new_status") == "queued" for c in requeued), requeued
    valkey.persist.assert_awaited()


@pytest.mark.asyncio
async def test_shutdown_cancel_keeps_user_cancellation_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A task the user cancelled must never be resurrected by the requeue."""
    qc = _shutdown_queue_client(user_cancelled=True)
    valkey = await _drive_shutdown_cancel(monkeypatch, qc)

    assert "cancelled" in _statuses(valkey)
    assert "failed" not in _statuses(valkey)


@pytest.mark.asyncio
async def test_shutdown_cancel_stays_terminal_without_crash_retry_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operation the crash table marks non-recoverable keeps today's behavior."""
    qc = _shutdown_queue_client(retry_on_crash=False)
    valkey = await _drive_shutdown_cancel(monkeypatch, qc)

    assert "cancelled" in _statuses(valkey)
    assert "failed" not in _statuses(valkey)


@pytest.mark.asyncio
async def test_user_cancel_while_running_stays_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancel outside shutdown (worker still running) is terminal, as before."""
    qc = _shutdown_queue_client()
    valkey = await _drive_shutdown_cancel(monkeypatch, qc, running=True)

    assert "cancelled" in _statuses(valkey)
    assert "failed" not in _statuses(valkey)
