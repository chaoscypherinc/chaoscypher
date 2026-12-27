# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Custom async queue worker with per-queue concurrency control.

Replaces ARQ's run_worker() with a lightweight implementation that uses
the existing ``queue:{name}:pending`` sorted sets as the primary job queue.
Each queue gets its own asyncio poller with a semaphore for concurrency.

Example:
    worker = QueueWorker(
        client=valkey_conn,
        queues_config={
            "llm": {"concurrency": 1, "max_tries": 5, "timeout": 3600},
            "operations": {"concurrency": 8, "max_tries": 5, "timeout": 3600},
        },
        handlers={"llm": {"chat": handler_fn}, "operations": {...}},
    )
    await worker.run()

"""

import asyncio
import contextlib
import json
import random
import signal
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import DatabaseNotReadyError
from chaoscypher_core.queue.client import (
    GUARDED_OK,
    TASK_KEY_PREFIX,
    compose_pending_score,
    task_priority,
)
from chaoscypher_core.queue.reconciler import reconcile_queue
from chaoscypher_core.queue.service import (
    _execute_handler,
    classify_error,
    provider_wait_seconds,
)
from chaoscypher_core.queue.utils import iso_now as _iso_now
from chaoscypher_core.queue.worker_timeouts import reconciler_cutoff_seconds
from chaoscypher_core.utils.task_callbacks import log_task_exception


if TYPE_CHECKING:
    from valkey.asyncio import Valkey


logger = structlog.get_logger(__name__)

# How often a task whose database is not ready is asked for again, and for how long.
_PUT_OFF_SECONDS = 300
_PUT_OFF_LIMIT_SECONDS = 7 * 86400

_CLAIM_DUE_SCRIPT = (Path(__file__).parent / "scripts" / "claim_due.lua").read_text(
    encoding="utf-8"
)


async def _await_result(result: Any) -> Any:
    """Await a queue client result if it's a coroutine, otherwise return it directly.

    Async clients may return either a coroutine or an immediate value
    depending on pipeline mode. This helper normalises both cases.

    Args:
        result: The return value from a queue command (may be awaitable).

    Returns:
        The resolved value.

    """
    if isinstance(result, (int, bool, str, bytes, list, dict, type(None))):
        return result
    return await result


async def _heartbeat_refresher(
    task_id: str,
    refresh: Callable[[str, int], Awaitable[None]],
    refresh_interval: float,
    ttl_seconds: int,
) -> None:
    """Refresh a task's heartbeat key at a fixed interval until cancelled.

    Runs on the SAME event loop as the handler coroutine. If the handler
    blocks the loop (CPU-bound work, deadlock), this task also stops
    firing, the heartbeat key expires, and the reconciler classifies
    the task as abandoned — exactly the desired behavior.

    Args:
        task_id: Task to refresh.
        refresh: Bound QueueClient.refresh_heartbeat callable.
        refresh_interval: Seconds between refreshes. Must be < ttl / 2.
        ttl_seconds: TTL applied on each refresh.
    """
    # CancelledError propagates naturally when the handler task completes
    # and this refresher coroutine is cancelled. A failed refresh (e.g. a
    # transient Valkey blip) must NOT kill the loop: the handler is still
    # running, and a silently-dead refresher lets the TTL lapse so the
    # reconciler requeues live work. Log and retry at the next interval —
    # if the outage persists past the TTL, abandonment classification is
    # then a truthful signal rather than a refresher artifact.
    while True:
        await asyncio.sleep(refresh_interval)
        try:
            await refresh(task_id, ttl_seconds)
        except Exception:
            logger.warning("heartbeat_refresh_failed", task_id=task_id, exc_info=True)


async def _run_with_heartbeat(
    task_id: str,
    coro_factory: Callable[[], Awaitable[Any]],
    refresh: Callable[[str, int], Awaitable[None]],
    refresh_interval: float,
    ttl_seconds: int,
) -> Any:
    """Run a handler coroutine while a background task refreshes the heartbeat.

    The refresher is started as an asyncio.Task BEFORE the handler coroutine,
    and is cancelled in a finally block when the handler finishes or throws.
    Both tasks share the same event loop — this is a non-negotiable design
    constraint: if the refresher ran in a thread, it would keep pinging
    even when the handler is wedged, and the reconciler would never
    detect the abandoned task.

    Args:
        task_id: Task being executed.
        coro_factory: Zero-arg callable that returns the handler coroutine.
            A factory (not a pre-built coroutine) is used so the handler
            isn't created until the refresher is in place.
        refresh: Bound QueueClient.refresh_heartbeat.
        refresh_interval: Seconds between heartbeat refreshes.
        ttl_seconds: Heartbeat TTL.

    Returns:
        The handler's return value.

    Raises:
        Any exception raised by the handler is re-raised to the caller.
    """
    refresher = asyncio.create_task(
        _heartbeat_refresher(task_id, refresh, refresh_interval, ttl_seconds)
    )
    try:
        return await coro_factory()
    finally:
        refresher.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await refresher


class QueueWorker:
    """Async queue worker with per-queue concurrency control.

    Polls ``queue:{name}:pending`` sorted sets highest score first, dispatches
    tasks to registered handlers, and manages lifecycle via signals.

    Attributes:
        client: Async Valkey connection.
        queues_config: Per-queue settings (concurrency, max_tries, timeout).
        handlers: Nested dict of queue -> operation -> handler callable.

    """

    def __init__(
        self,
        client: Valkey,
        queues_config: dict[str, dict[str, Any]],
        handlers: dict[str, dict[str, Any]],
        poll_interval: float = 0.5,
        health_report_interval: int = 2,
        drain_timeout: float = 30.0,
        semaphore_acquire_timeout: float = 1.0,
        poller_error_delay: float = 1.0,
        # Self-healing params
        queue_client: Any = None,
        heartbeat_ttl_seconds: int = 30,
        heartbeat_refresh_interval_seconds: int = 10,
        reconcile_interval_seconds: int = 30,
    ) -> None:
        """Initialize the worker.

        Args:
            client: Connected ``valkey.asyncio.Valkey`` instance.
            queues_config: Per-queue configuration, e.g.
                ``{"llm": {"concurrency": 1, "max_tries": 5, "timeout": 3600}}``.
            handlers: Registered task handlers keyed by queue then operation.
            poll_interval: Seconds between queue polls when idle (default 0.5).
            health_report_interval: Seconds between health report updates.
            drain_timeout: Maximum seconds to wait for in-flight tasks on shutdown.
            semaphore_acquire_timeout: Seconds to wait for a concurrency slot
                before re-checking the shutdown flag.
            poller_error_delay: Seconds to pause after a poller exception before
                re-entering the poll loop.
            queue_client: Typed QueueClient for self-healing features
                (heartbeat lifecycle, atomic-complete). When None, the worker
                degrades gracefully to bare SREM on completion.
            heartbeat_ttl_seconds: TTL for heartbeat keys in seconds.
            heartbeat_refresh_interval_seconds: Interval between heartbeat
                refreshes in seconds. Must be less than half of the TTL.
            reconcile_interval_seconds: Interval between periodic
                reconciliation passes in seconds.

        """
        self.client = client
        # Called by its hash: the text goes over only when the server does not know it.
        self._claim_script = client.register_script(_CLAIM_DUE_SCRIPT)
        self.queues_config = queues_config
        self.handlers = handlers
        self.poll_interval = poll_interval
        self._health_report_interval = health_report_interval
        self._drain_timeout = drain_timeout
        self._semaphore_acquire_timeout = semaphore_acquire_timeout
        self._poller_error_delay = poller_error_delay

        self._running = False
        # True once SIGTERM or Ctrl-C asked for the end, rather than the program itself.
        self.signalled = False
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self._pollers: list[asyncio.Task[Any]] = []
        self._background_tasks: list[asyncio.Task[Any]] = []

        # Self-healing: typed QueueClient for heartbeat lifecycle and
        # atomic-complete. In normal deployments this is always set.
        self._queue_client: Any = queue_client
        self._heartbeat_ttl_seconds: int = heartbeat_ttl_seconds
        self._heartbeat_refresh_interval_seconds: int = heartbeat_refresh_interval_seconds
        self._reconcile_interval_seconds: int = reconcile_interval_seconds

    def _allows_queue_transient_retry(self, queue_name: str, operation: str) -> bool:
        """Return whether the worker should retry transient failures.

        QueueClient carries the per-handler policy from HandlerSpec. When a
        worker is built without QueueClient (common in unit tests and simple
        harnesses), preserve the historical behavior and allow retries.
        """
        if self._queue_client is None:
            return True

        get_policy = getattr(self._queue_client, "get_transient_retry_policy", None)
        if get_policy is None:
            return True
        return bool(get_policy(queue_name, operation))

    def _allows_queue_crash_retry(self, queue_name: str, operation: str) -> bool:
        """Return whether this operation is recoverable after a worker crash.

        Mirrors ``_allows_queue_transient_retry`` but reads the crash policy
        (``HandlerSpec.retry_on_crash``, canonically
        ``chaoscypher_core.constants.OPERATION_RETRY_ON_CRASH``) — the same
        policy the reconciler consults before requeueing a task abandoned by
        a hard kill. Without a QueueClient (unit harnesses) assume False, so
        a worker with no policy source keeps today's terminal behavior.
        """
        if self._queue_client is None:
            return False

        get_policy = getattr(self._queue_client, "get_retry_policy", None)
        if get_policy is None:
            return False
        return bool(get_policy(queue_name, operation))

    async def _cancel_is_user_initiated(self, task_id: str) -> bool:
        """Return True when a caller explicitly cancelled this task.

        The durable cancel flag is set before the status CAS in
        ``cancel_task``, so it is the authoritative signal — a user cancel
        must never be resurrected by the shutdown requeue below.
        Fails CLOSED: if the flag cannot be read, treat the cancel as
        user-initiated and keep the terminal write.
        """
        if self._queue_client is None:
            return True
        try:
            return bool(await self._queue_client.is_task_cancelled(task_id))
        except Exception:
            logger.exception("cancel_flag_read_failed", task_id=task_id)
            return True

    async def _record_cancelled_task(
        self,
        task_id: str,
        queue_name: str,
        operation: str,
        attempts: int,
        max_tries: int,
    ) -> tuple[int, int] | None:
        """Record a cancelled task, requeueing it when shutdown caused it.

        A shutdown-initiated cancel is, from the task's point of view, a
        crash — and a SIGKILL is RECOVERED: the running-set entry outlives
        the process and the reconciler requeues it via
        ``requeue_atomic.lua``. Writing terminal ``cancelled`` is strictly
        worse, because ``cancelled`` is precisely the status that script
        (and ``retry_task``) refuses, so a GRACEFUL restart permanently
        loses ``retry_on_crash`` work that a hard kill would have kept.

        Crash-retryable work is therefore handed to the same transient-retry
        path the timeout arm uses: mark it transiently failed and let
        ``_finish_task_cleanup`` schedule the requeue, which already does the
        cancel re-check, the guarded CAS, the PERSIST that clears the
        dead-letter TTL, and the priority-preserving re-add.

        A user cancel, an operation with no crash-retry budget, an exhausted
        attempt count, or a cancel arriving while the worker is still running
        all keep the terminal ``cancelled`` write.

        Returns:
            The ``pending_retry`` tuple for ``_finish_task_cleanup`` to act
            on, or None when the task was recorded terminally.

        """
        logger.info("task_cancelled_by_worker", task_id=task_id)

        requeue_after_shutdown = (
            not self._running
            and self._allows_queue_crash_retry(queue_name, operation)
            and attempts + 1 < max_tries
            and not await self._cancel_is_user_initiated(task_id)
        )

        if not requeue_after_shutdown:
            await _await_result(
                self.client.hset(
                    f"queue:task:{task_id}",
                    mapping={
                        "status": "cancelled",
                        "error": "Task cancelled during shutdown",
                        "completed_at": _iso_now(),
                    },
                )
            )
            return None

        await _await_result(
            self.client.hset(
                f"queue:task:{task_id}",
                mapping={
                    "status": "failed",
                    "error": "Worker shut down before the task completed",
                    "error_type": "transient",
                    "completed_at": _iso_now(),
                },
            )
        )
        logger.info(
            "task_requeued_after_shutdown",
            task_id=task_id,
            queue=queue_name,
            attempt=attempts + 1,
            max_tries=max_tries,
        )
        return (attempts + 1, max_tries)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Start all pollers and background tasks, then wait for shutdown."""
        self._running = True
        self._install_signal_handlers()

        # Self-healing: clean up anything the previous worker instance
        # left behind (orphans, abandoned tasks) before starting to
        # claim new work. Safe no-op when _queue_client is not injected.
        await self._startup_reconcile()

        # Start a poller coroutine per queue
        for queue_name, config in self.queues_config.items():
            task = asyncio.create_task(
                self._poll_queue(queue_name, config),
                name=f"poller-{queue_name}",
            )
            self._pollers.append(task)

        # Start health publisher
        health_task = asyncio.create_task(
            self._publish_health(),
            name="health-publisher",
        )
        self._background_tasks.append(health_task)

        # Self-healing: periodic reconciliation loop. No-op when
        # _queue_client is not injected.
        reconcile_task = asyncio.create_task(
            self._reconcile_loop(),
            name="reconcile-loop",
        )
        self._background_tasks.append(reconcile_task)

        logger.info(
            "worker_started",
            queues=list(self.queues_config.keys()),
            total_handlers=sum(len(h) for h in self.handlers.values()),
        )

        # Wait until all pollers complete (they exit when self._running is False)
        await asyncio.gather(*self._pollers, return_exceptions=True)

        # Drain active tasks
        await self._drain_active_tasks(timeout=self._drain_timeout)

        # Cancel background tasks
        for bg in self._background_tasks:
            bg.cancel()
        await asyncio.gather(*self._background_tasks, return_exceptions=True)

        # Clean up health keys. The running set stays: what is left in it is
        # another worker's task, or one whose end could not be recorded, and
        # the reconciler finds both only there.
        for queue_name in self.queues_config:
            await self.client.delete(f"queue:{queue_name}:health")

        logger.info("worker_stopped")

    # ------------------------------------------------------------------
    # Queue Polling
    # ------------------------------------------------------------------

    async def _poll_queue(self, queue_name: str, config: dict[str, Any]) -> None:
        """Poll a single queue with semaphore gating.

        Args:
            queue_name: Logical queue name (e.g. "llm").
            config: Queue configuration dict.

        """
        concurrency = config.get("concurrency", 1)
        semaphore = asyncio.Semaphore(concurrency)

        logger.info(
            "poller_started",
            queue=queue_name,
            concurrency=concurrency,
        )

        while self._running:
            # Wait for a semaphore slot (with timeout so we can check _running)
            try:
                acquired = False
                try:
                    await asyncio.wait_for(
                        semaphore.acquire(), timeout=self._semaphore_acquire_timeout
                    )
                    acquired = True
                except TimeoutError:
                    continue  # Re-check self._running

                task_id = await self._claim_due(queue_name)
                if task_id is None:
                    semaphore.release()
                    acquired = False
                    await asyncio.sleep(self.poll_interval)
                    continue

                # Spawn processing task (semaphore released on completion)
                process_task = asyncio.create_task(
                    self._process_task(task_id, queue_name, config, semaphore),
                    name=f"task-{task_id[:8]}",
                )
                self._active_tasks[task_id] = process_task

                # Define callback with explicit type hint for task parameter
                def task_done_callback(t: asyncio.Task[Any], tid: str = task_id) -> None:
                    """Log any escaped exception, then drop the task from the registry.

                    ``_process_task`` marks its own failures, so a retrieved
                    exception here is defense-in-depth — without the retrieval
                    an escaped exception vanishes silently (the contract
                    ``log_task_exception`` exists for).
                    """
                    log_task_exception(t)
                    self._task_done(tid)

                process_task.add_done_callback(task_done_callback)
                # Do NOT release semaphore here — _process_task does it in finally

            except asyncio.CancelledError:
                if acquired:
                    semaphore.release()
                break
            except Exception:
                if acquired:
                    semaphore.release()
                logger.exception("poller_error", queue=queue_name)
                await asyncio.sleep(self._poller_error_delay)

        logger.info("poller_stopped", queue=queue_name)

    def _task_done(self, task_id: str) -> None:
        """Callback when a task future completes."""
        self._active_tasks.pop(task_id, None)

    async def _claim_due(self, queue_name: str) -> str | None:
        """Take the first due task out of the pending set (``claim_due.lua``).

        Scores encode priority minus a seq/_PENDING_SCORE_SEQ_SCALE fraction
        (queue/client.py), so FIFO holds within a tier. Tasks whose
        ``retry_after`` has not come yet keep their place and hold up nobody.

        Args:
            queue_name: Queue to take from.

        Returns:
            The task's id, or None when no pending task is due.

        """
        raw = await _await_result(
            self._claim_script(
                keys=[f"queue:{queue_name}:pending"],
                args=[repr(time.time()), TASK_KEY_PREFIX],
            )
        )
        if raw is None:
            return None
        return raw.decode() if isinstance(raw, bytes) else str(raw)

    # ------------------------------------------------------------------
    # Task Processing
    # ------------------------------------------------------------------

    async def _handle_processing_error(
        self, task_id: str, queue_name: str, exc: BaseException
    ) -> None:
        """Log a pre/post-dispatch failure and best-effort mark the task failed.

        See ``_process_task``'s outer except arm: without the terminal-failed
        write the task would be permanently lost (removed from ``running`` by
        the finally, hash still ``queued``, invisible to recovery). The write
        itself is guarded — if Valkey is down, the log line is the trace.
        """
        logger.exception("task_processing_error", task_id=task_id, queue=queue_name)
        try:
            await self._mark_task_failed_terminal(
                task_id,
                {
                    "status": "failed",
                    "error": f"Task processing error: {exc}",
                    "error_type": "permanent",
                    "completed_at": _iso_now(),
                },
            )
        except Exception:
            logger.exception(
                "task_processing_error_mark_failed_write_failed",
                task_id=task_id,
                queue=queue_name,
            )

    async def _mark_task_failed_terminal(self, task_id: str, fields: dict[str, str]) -> None:
        """HSET terminal-failed fields and apply dead-letter retention TTL.

        Routes through ``QueueClient.mark_task_failed_terminal`` when the
        typed client is injected so the EXPIRE is paired with the HSET.
        Falls back to a bare HSET when ``_queue_client`` is ``None`` (the
        pre-injection path used by some test harnesses) so behavior matches
        the legacy code path for those callers.
        """
        if self._queue_client is not None:
            await self._queue_client.mark_task_failed_terminal(task_id, fields)
            return
        await _await_result(self.client.hset(f"queue:task:{task_id}", mapping=fields))

    async def _payload_version_supported(
        self,
        task_id: str,
        queue_name: str,
        operation: str,
        raw_version: str | None,
        data: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Return True if the task's payload_version is supported by this worker.

        Missing version is treated as v1 (transitional — this is the migration
        commit that introduces the field; pre-existing queued tasks still need
        to drain). Future-incompatible versions are marked failed permanently
        with no retry so they don't starve queue capacity. Before returning
        False the worker also calls into ``upgrade_recovery.apply_upgrade_recovery``
        so the owning resource (source row, chat) flips to a user-visible
        "interrupted by upgrade — retry" state instead of sitting in
        ``extracting`` / ``processing`` forever.
        """
        from chaoscypher_core.queue.client import SUPPORTED_PAYLOAD_VERSIONS

        payload_version = int(raw_version) if raw_version else 1
        if payload_version in SUPPORTED_PAYLOAD_VERSIONS:
            return True

        error_msg = (
            f"Unsupported payload_version={payload_version} "
            f"(supported={sorted(SUPPORTED_PAYLOAD_VERSIONS)})"
        )
        logger.error(
            "task_unsupported_payload_version",
            task_id=task_id,
            queue=queue_name,
            operation=operation,
            payload_version=payload_version,
            supported=sorted(SUPPORTED_PAYLOAD_VERSIONS),
        )

        # Mark-and-prompt recovery — transition the owning resource to a
        # retry-friendly state. Best-effort; the queue task is marked failed
        # regardless of recovery outcome. ``apply_upgrade_recovery`` opens a
        # SQLite session and commits under the writer lock, so it runs in a
        # thread: this fires once per queued task during a rollout — exactly
        # when the queue is full — and inline it stalled every in-flight
        # handler on this loop (and their heartbeat refreshers).
        try:
            from chaoscypher_core.queue.upgrade_recovery import apply_upgrade_recovery

            await asyncio.to_thread(
                apply_upgrade_recovery,
                operation=operation,
                data=data or {},
                metadata=metadata or {},
                task_id=task_id,
                payload_version=payload_version,
            )
        except Exception as exc:
            logger.warning(
                "upgrade_recovery_dispatch_failed",
                task_id=task_id,
                operation=operation,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )

        await self._mark_task_failed_terminal(
            task_id,
            {
                "status": "failed",
                "error": error_msg,
                "error_type": "permanent",
                "completed_at": _iso_now(),
            },
        )
        return False

    async def _process_task(  # noqa: PLR0911 — linear guard-return flow, each branch is a distinct dispatch outcome; dead-letter retention adds 2 terminal/non-terminal gates that read cleanest co-located with the existing fail sites
        self,
        task_id: str,
        queue_name: str,
        config: dict[str, Any],
        semaphore: asyncio.Semaphore,
    ) -> Any:
        """Process a single task: read hash, dispatch handler, update status.

        Args:
            task_id: The task's unique identifier.
            queue_name: Which queue this task came from.
            config: Queue configuration (max_tries, timeout, etc.).
            semaphore: Semaphore to release when done.

        Returns:
            Handler result, or None on failure.

        """
        running_key = f"queue:{queue_name}:running"
        # Track retry info to schedule AFTER semaphore release
        pending_retry: tuple[int, int] | None = None
        # What the provider asked to wait before that retry, in seconds.
        provider_wait = 0.0
        # The status that refused the claim. ``running`` means the task runs
        # elsewhere: its set entry and heartbeat belong to that run and stay.
        refused_by: str | None = None
        structlog.contextvars.bind_contextvars(task_id=task_id, queue=queue_name)
        try:
            # CLAIM ORDER: set the heartbeat key BEFORE adding to the
            # running set. This prevents the reconciler from observing
            # a just-claimed task as dead during the gap between the two
            # operations. When _queue_client is None (pre-injection
            # fallback), the heartbeat step is skipped and the bare
            # SREM cleanup path runs in finally.
            if self._queue_client is not None:
                await self._queue_client.set_heartbeat(
                    task_id, ttl_seconds=self._heartbeat_ttl_seconds
                )
            await _await_result(self.client.sadd(running_key, task_id))

            # Read task data from hash
            raw = await _await_result(self.client.hgetall(f"queue:task:{task_id}"))
            if not raw:
                logger.warning("task_hash_missing", task_id=task_id, queue=queue_name)
                return None

            # Decode bytes
            task_data = {
                (k.decode() if isinstance(k, bytes) else k): (
                    v.decode() if isinstance(v, bytes) else v
                )
                for k, v in raw.items()
            }

            operation = task_data.get("operation", "")
            data = json.loads(task_data.get("data", "{}"))
            metadata = json.loads(task_data.get("metadata", "{}"))
            result_ttl = int(task_data.get("result_ttl", "3600"))
            attempts = int(task_data.get("attempts", "0"))
            max_tries = config["max_tries"]
            timeout = config["timeout"]

            # Payload-version gate: refuse to dispatch unknown versions.
            # Pass data + metadata so the recovery handler can find the
            # owning resource (source_id / chat_id) when marking it as
            # interrupted-by-upgrade.
            if not await self._payload_version_supported(
                task_id,
                queue_name,
                operation,
                task_data.get("payload_version"),
                data=data,
                metadata=metadata,
            ):
                return None

            # Increment attempts
            await _await_result(self.client.hincrby(f"queue:task:{task_id}", "attempts", 1))

            # Look up handler
            handler = self.handlers.get(queue_name, {}).get(operation)
            if handler is None:
                error_msg = f"No handler registered for {queue_name}:{operation}"
                logger.error("no_handler", task_id=task_id, queue=queue_name, operation=operation)
                await self._mark_task_failed_terminal(
                    task_id,
                    {
                        "status": "failed",
                        "error": error_msg,
                        "completed_at": _iso_now(),
                    },
                )
                return None

            # Mark running — guarded claim. On refusal the finally cleanup
            # (SREM + semaphore release) still runs, except for a duplicate of
            # a running task, where only the semaphore is released.
            refused_by = await self._claim_running(task_id, queue_name, task_data)
            if refused_by is not None:
                return None

            # Execute with timeout. When _queue_client is available,
            # _run_with_heartbeat drives a background asyncio.Task on the
            # same event loop that refreshes the heartbeat TTL, so a
            # handler that hangs also stops the heartbeat.
            # Dead-letter retention TTL for the failed task hash. Only the
            # *last* attempt of a transient error becomes a true terminal
            # failure (worker schedules no retry); the handler's permanent
            # path applies the TTL unconditionally because permanent
            # failures never retry. ``_execute_handler`` handles that gating.
            failed_result_ttl = (
                self._queue_client.failed_result_ttl if self._queue_client is not None else None
            )

            def _make_handler_coro() -> Awaitable[Any]:
                """Build the timeout-wrapped handler coroutine on demand.

                Deferred construction lets ``_run_with_heartbeat`` start the
                refresher task before the handler coroutine exists, so a
                never-awaited coroutine is never created if refresher setup
                fails. Invoked exactly once per task attempt.
                """
                return asyncio.wait_for(
                    _execute_handler(
                        handler,
                        task_id,
                        queue_name,
                        operation,
                        data,
                        metadata,
                        result_ttl,
                        self.client,
                        failed_result_ttl=failed_result_ttl,
                    ),
                    timeout=timeout,
                )

            try:
                if self._queue_client is not None:
                    return await _run_with_heartbeat(
                        task_id=task_id,
                        coro_factory=_make_handler_coro,
                        refresh=self._queue_client.refresh_heartbeat,
                        refresh_interval=self._heartbeat_refresh_interval_seconds,
                        ttl_seconds=self._heartbeat_ttl_seconds,
                    )
                return await _make_handler_coro()

            except TimeoutError:
                error_msg = f"Task timed out after {timeout}s"
                logger.exception("task_timeout", task_id=task_id, timeout=timeout)
                failed_fields = {
                    "status": "failed",
                    "error": error_msg,
                    "error_type": "transient",
                    "completed_at": _iso_now(),
                }
                # Schedule retry AFTER semaphore release (see finally block).
                # Only apply the dead-letter retention TTL when this is the
                # last attempt — otherwise ``_retry_task`` resets the status
                # back to ``queued`` and a long EXPIRE would auto-delete a
                # healthy in-flight task.
                will_retry = (
                    self._allows_queue_transient_retry(queue_name, operation)
                    and attempts + 1 < max_tries
                )
                if will_retry:
                    pending_retry = (attempts + 1, max_tries)
                    await _await_result(
                        self.client.hset(f"queue:task:{task_id}", mapping=failed_fields)
                    )
                else:
                    await self._mark_task_failed_terminal(task_id, failed_fields)
                return None

            except asyncio.CancelledError:
                pending_retry = await self._record_cancelled_task(
                    task_id, queue_name, operation, attempts, max_tries
                )
                raise

            except Exception as exc:
                pending_retry = await self._after_handler_error(
                    task_id, queue_name, operation, exc, task_data, max_tries
                )
                provider_wait = provider_wait_seconds(exc)
                return None

        except Exception as exc:
            # Pre/post-dispatch failure (Valkey blip, malformed hash JSON, a
            # non-integer numeric field): the handler excepts above never saw
            # it. Without this arm the exception escaped the coroutine while
            # the finally below removed the task from the running set —
            # leaving a hash still reading ``status="queued"`` that sat in
            # neither pending nor running, invisible to the reconciler (which
            # scans only the running set) and to rehydration (which skips
            # present hashes): a permanently lost task. Mark it terminally
            # failed so the failure is visible and dead-lettered instead.
            await self._handle_processing_error(task_id, queue_name, exc)
            return None

        finally:
            await self._finish_task_cleanup(
                task_id,
                queue_name,
                running_key,
                semaphore,
                pending_retry,
                provider_wait=provider_wait,
                runs_elsewhere=refused_by == "running",
            )

    async def _after_handler_error(
        self,
        task_id: str,
        queue_name: str,
        operation: str,
        exc: Exception,
        task_data: dict[str, Any],
        max_tries: int,
    ) -> tuple[int, int] | None:
        """Decide what becomes of a task whose handler raised.

        ``_execute_handler`` already updated the hash for permanent errors (and
        applied the dead-letter retention TTL itself). For transient errors it
        re-raises, so the retry is decided here.

        Returns:
            ``(attempt, max_tries)`` when the task is to be tried again.
        """
        if isinstance(exc, DatabaseNotReadyError):
            # Before the running-set cleanup, so the task is always in a set.
            await self._put_off_task(task_id, queue_name, exc.message, task_data)
            return None
        if classify_error(exc) != "transient":
            return None
        attempt = int(task_data.get("attempts", "0")) + 1
        if self._allows_queue_transient_retry(queue_name, operation) and attempt < max_tries:
            return attempt, max_tries
        if self._queue_client is not None:
            # Terminal transient — no retry budget left. Apply the dead-letter
            # retention TTL on top of the failed-status write that
            # ``_execute_handler`` already performed.
            await _await_result(
                self.client.expire(f"queue:task:{task_id}", self._queue_client.failed_result_ttl)
            )
        return None

    async def _claim_running(
        self,
        task_id: str,
        queue_name: str,
        task_data: dict[str, Any],
    ) -> str | None:
        """Stamp ``running`` on the task hash, refusing a raced status change.

        A cancel landing in the claim→dispatch window writes ``cancelled``
        while the task sits in neither the pending zset nor (yet) the running
        stamp; an unguarded HSET here would silently resurrect it and the
        handler would run anyway. With a queue client the claim is a guarded
        CAS (``allowed_from=("queued",)``); the pre-injection fallback checks
        the already-read hash snapshot for a terminal status before the
        plain HSET.

        Returns:
            None when the claim succeeded and dispatch may proceed; otherwise
            the status that refused it (``running`` for a second copy of a task
            some worker is on).
        """
        fields = {"started_at": _iso_now()}
        if task_data.get("waiting_reason"):
            fields["waiting_reason"] = ""
        if self._queue_client is not None:
            outcome = await self._queue_client.guarded_status_write(
                task_id,
                new_status="running",
                allowed_from=("queued",),
                extra_fields=fields,
            )
            if outcome != GUARDED_OK:
                logger.info(
                    "task_claim_refused_status_changed",
                    task_id=task_id,
                    queue=queue_name,
                    outcome=outcome,
                )
                return str(outcome)
            return None

        if task_data.get("status") in {"completed", "failed", "cancelled"}:
            logger.info(
                "task_claim_refused_status_changed",
                task_id=task_id,
                queue=queue_name,
                outcome=task_data.get("status"),
            )
            return str(task_data["status"])
        await _await_result(
            self.client.hset(
                f"queue:task:{task_id}",
                mapping={"status": "running", **fields},
            )
        )
        return None

    async def _finish_task_cleanup(
        self,
        task_id: str,
        queue_name: str,
        running_key: str,
        semaphore: asyncio.Semaphore,
        pending_retry: tuple[int, int] | None,
        *,
        provider_wait: float = 0.0,
        runs_elsewhere: bool = False,
    ) -> None:
        """Ack completion, release the slot, schedule any retry, unbind context.

        Runs as ``_process_task``'s finally. Exception-safe by construction:
        a failing completion ack (Valkey blip) MUST NOT abort the rest of
        cleanup — the task stays in the running set and the reconciler
        recovers it once its heartbeat lapses, but the semaphore below must
        still be released, or the slot leaks until restart (a total stall on
        the LLM queue, whose concurrency is 1). ``runs_elsewhere`` skips the
        ack: this was a second copy of a task whose run is still going.
        """
        try:
            # COMPLETE ORDER: atomic SREM + DEL heartbeat via Lua. Both
            # operations happen or neither does, preventing a reconciler
            # race where the task looks abandoned between the two cleanup
            # calls. Falls back to bare SREM when _queue_client is not
            # injected.
            try:
                if runs_elsewhere:
                    pass
                elif self._queue_client is not None:
                    await self._queue_client.complete_task_atomic(queue_name, task_id)
                else:
                    await _await_result(self.client.srem(running_key, task_id))
            except Exception:
                logger.exception("task_completion_ack_failed", task_id=task_id, queue=queue_name)
            finally:
                # Release semaphore BEFORE any retry scheduling to avoid
                # blocking the queue slot during backoff (especially
                # critical for LLM queue with concurrency=1).
                semaphore.release()

            # Schedule retry after semaphore is released
            if pending_retry is not None:
                try:
                    await self._retry_task(
                        task_id,
                        queue_name,
                        pending_retry[0],
                        pending_retry[1],
                        provider_wait=provider_wait,
                    )
                except Exception:
                    logger.exception(
                        "task_retry_schedule_failed", task_id=task_id, queue=queue_name
                    )
            elif not runs_elsewhere:
                try:
                    await self._restore_cancelled(task_id)
                except Exception:
                    logger.exception("task_cancel_restore_failed", task_id=task_id)
        finally:
            structlog.contextvars.unbind_contextvars("task_id", "queue")

    async def _restore_cancelled(self, task_id: str) -> None:
        """Put ``cancelled`` back on a task the user cancelled and a failure overwrote.

        A user's cancel beats a failure, but the failure writes do not look at
        the status. Reading the flag after them closes the race: ``cancel_task``
        sets the flag before the status, so a status that was overwritten has its
        flag. The guard leaves a task that completed after all as it is.
        """
        if self._queue_client is None or not await self._queue_client.is_task_cancelled(task_id):
            return
        raw_ttl = await _await_result(self.client.hget(f"queue:task:{task_id}", "result_ttl"))
        await self._queue_client.guarded_status_write(
            task_id,
            new_status="cancelled",
            allowed_from=("failed",),
            extra_fields={"error": "Task cancelled", "error_type": ""},
            expire_seconds=int(raw_ttl or 3600),
        )

    async def _retry_task(
        self,
        task_id: str,
        queue_name: str,
        attempt: int,
        max_tries: int,
        *,
        provider_wait: float = 0.0,
    ) -> None:
        """Re-add a task to the pending queue with a delayed retry_after timestamp.

        Stores a ``retry_after`` epoch timestamp in the task hash so the poller
        can check whether the backoff has elapsed before processing (2026-08-15:
        this is still the ONLY thing that gates actual dispatch — unchanged by
        the scoring fix below). The task is also re-added to the pending ZSET
        at the CURRENT TAIL of its priority tier — a fresh sequence draw from
        the same per-queue counter ``compose_pending_score`` uses for a plain
        enqueue, not a synthetic "due position" derived from wall-clock time.
        See ``QueueClient``'s module comment above ``_PENDING_SCORE_SEQ_SCALE``
        for why a time-derived fraction here would eventually invert priority
        ordering against fresh work.

        Backoff schedule: 5s, 10s, 20s, 40s, 80s, 160s, then capped at 300s
        base (exponential doubling) with random jitter at 50-150% of the
        base to avoid thundering herd.

        Args:
            task_id: Task to retry.
            queue_name: Queue to re-add to.
            attempt: Current attempt number (1-based).
            max_tries: Maximum allowed attempts.
            provider_wait: Seconds the provider asked to wait (a rate limit);
                the retry comes no earlier.

        """
        base_backoff = min(5 * (2 ** (attempt - 1)), 300)
        backoff = base_backoff * (0.5 + random.random())  # noqa: S311 — non-crypto jitter
        backoff = max(backoff, provider_wait)

        logger.info(
            "task_retry_scheduled",
            task_id=task_id,
            queue=queue_name,
            attempt=attempt,
            max_tries=max_tries,
            backoff_seconds=round(backoff, 1),
        )

        # Reset status to queued — but never resurrect a cancelled task.
        # A cancel that lands while the task is running CASes
        # ``running → cancelled``, and the transient-failure write then
        # clobbers that to ``failed`` before this method runs, so the hash
        # status alone cannot be trusted: consult the durable cancel flag
        # first (set before the status CAS in ``cancel_task``), repairing
        # the clobbered status instead of requeueing. The requeue itself is
        # a guarded CAS from ``failed`` — the same refusal both sibling
        # requeue paths (cancel-path ``retry_task``, the reconciler's Lua)
        # already implement — closing the inverse race where a cancel lands
        # between the failure write and this requeue.
        if self._queue_client is not None:
            if await self._queue_client.is_task_cancelled(task_id):
                await _await_result(
                    self.client.hset(
                        f"queue:task:{task_id}",
                        mapping={
                            "status": "cancelled",
                            "error": "Task cancelled during retry backoff",
                            "completed_at": _iso_now(),
                        },
                    )
                )
                logger.info(
                    "task_retry_refused_cancelled",
                    task_id=task_id,
                    queue=queue_name,
                    attempt=attempt,
                )
                return
            outcome = await self._queue_client.guarded_status_write(
                task_id,
                new_status="queued",
                allowed_from=("failed",),
                extra_fields={
                    "error": "",
                    "error_type": "",
                    "retry_after": str(time.time() + backoff),
                    "waiting_since": "",
                    "waiting_reason": "",
                },
            )
            if outcome != GUARDED_OK:
                logger.info(
                    "task_retry_refused_status_changed",
                    task_id=task_id,
                    queue=queue_name,
                    outcome=outcome,
                )
                return
        else:
            # Pre-injection fallback (test harnesses without a queue
            # client): keep the plain write.
            await _await_result(
                self.client.hset(
                    f"queue:task:{task_id}",
                    mapping={
                        "status": "queued",
                        "error": "",
                        "error_type": "",
                        "retry_after": str(time.time() + backoff),
                    },
                )
            )

        # Defensive: clear any dead-letter retention TTL that an earlier
        # terminal-fail write may have applied. The worker's gating SHOULD
        # ensure the TTL is only set when no retry is scheduled, but PERSIST
        # is a cheap belt-and-suspenders against a re-queue silently
        # auto-deleting a healthy task hash.
        await _await_result(self.client.persist(f"queue:task:{task_id}"))

        # Get original priority
        raw_priority = await _await_result(self.client.hget(f"queue:task:{task_id}", "priority"))
        priority = float(task_priority(raw_priority))

        # Composite score: a fresh seq from the SAME per-queue counter a
        # plain enqueue() draws from, so the retry takes the current tail
        # position of its priority tier — not a time-derived fraction.
        # (A prior version subtracted (time.time() + backoff) / 1e10: that
        # fraction is fixed at schedule time, ~0.18 at any 2026-era epoch,
        # while a fresh enqueue's seq-based fraction keeps growing — the
        # two would cross and silently flip every outstanding retry to
        # the FRONT of its tier once the per-queue counter passed
        # ~1.965e11, well inside the documented tier-crossing ceiling.)
        # Dispatch eligibility is unaffected either way: `claim_due.lua`
        # passes over a task that is not due yet.
        seq = await _await_result(self.client.incr(f"queue:{queue_name}:seq"))
        score = compose_pending_score(priority, seq)
        await _await_result(self.client.zadd(f"queue:{queue_name}:pending", {task_id: score}))

    async def _put_off_task(
        self, task_id: str, queue_name: str, reason: str, task_data: dict[str, Any]
    ) -> None:
        """Queue a task again that could not begin: its database is not ready.

        The user may take days to confirm an upgrade, so this uses up no try and
        holds for every operation (nothing ran, so nothing can run twice). The
        task is asked for again every ``_PUT_OFF_SECONDS`` and fails after
        ``_PUT_OFF_LIMIT_SECONDS``. Its score lies below every priority tier: other
        work goes first (see ``_PENDING_SCORE_SEQ_SCALE`` in ``queue/client.py``).
        """
        now = time.time()
        since = float(task_data.get("waiting_since") or now)
        if now - since > _PUT_OFF_LIMIT_SECONDS:
            days = _PUT_OFF_LIMIT_SECONDS // 86400
            await self._mark_task_failed_terminal(
                task_id,
                {
                    "status": "failed",
                    "error": f"Gave up after {days} days. {reason}",
                    "error_type": "permanent",
                    "completed_at": _iso_now(),
                    "waiting_since": "",
                    "waiting_reason": "",
                },
            )
            return

        due = now + _PUT_OFF_SECONDS
        fields = {
            "retry_after": str(due),
            "waiting_since": str(since),
            "waiting_reason": reason,
        }
        if self._queue_client is not None:
            outcome = await self._queue_client.guarded_status_write(
                task_id, new_status="queued", allowed_from=("running",), extra_fields=fields
            )
            if outcome != GUARDED_OK:  # cancelled meanwhile
                logger.info(
                    "task_put_off_refused", task_id=task_id, queue=queue_name, outcome=outcome
                )
                return
        else:
            await _await_result(
                self.client.hset(f"queue:task:{task_id}", mapping={"status": "queued", **fields})
            )
        await _await_result(self.client.hincrby(f"queue:task:{task_id}", "attempts", -1))
        await _await_result(self.client.zadd(f"queue:{queue_name}:pending", {task_id: -due}))
        logger.info("task_put_off", task_id=task_id, queue=queue_name, error_message=reason)

    # ------------------------------------------------------------------
    # Health Publishing
    # ------------------------------------------------------------------

    async def _publish_health(self) -> None:
        """Publish worker health to the queue server every ``health_report_interval`` seconds.

        A failed write is logged and tried again at the next interval: ending here
        would show a healthy worker as offline until it is restarted, and its
        container's health check would restart it in the middle of its work.
        """
        try:
            while self._running:
                try:
                    for queue_name in self.queues_config:
                        await self._publish_queue_health(queue_name)
                except Exception as exc:
                    logger.warning(
                        "health_publish_failed", error_type=type(exc).__name__, error=str(exc)
                    )
                await asyncio.sleep(self._health_report_interval)
        except asyncio.CancelledError:
            pass

    async def _publish_queue_health(self, queue_name: str) -> None:
        """Write one queue's health hash: running and queued counts, concurrency, timestamp.

        The key's TTL is five times the publish interval (floor 10 s) so it
        auto-expires if the worker dies without flapping "offline" between
        publishes at a slower interval.
        """
        health_key = f"queue:{queue_name}:health"
        running_count = await _await_result(self.client.scard(f"queue:{queue_name}:running"))
        queued_count = await _await_result(self.client.zcard(f"queue:{queue_name}:pending"))
        await _await_result(
            self.client.hset(
                health_key,
                mapping={
                    "running": str(running_count),
                    "queued": str(queued_count),
                    "timestamp": _iso_now(),
                    "concurrency": str(self.queues_config[queue_name].get("concurrency", 1)),
                },
            )
        )
        await _await_result(
            self.client.expire(health_key, max(10, self._health_report_interval * 5))
        )

    # ------------------------------------------------------------------
    # Graceful Shutdown
    # ------------------------------------------------------------------

    def _install_signal_handlers(self) -> None:
        """Install SIGTERM/SIGINT handlers for graceful shutdown."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self._end_on_signal)
            except NotImplementedError:
                signal.signal(sig, lambda *_a: self._end_on_signal())

    @staticmethod
    def release_signal_handlers() -> None:
        """Let a signal end the process again, once ``run`` has returned and it goes on."""
        loop = asyncio.get_running_loop()
        for sig, default in (
            (signal.SIGTERM, signal.SIG_DFL),
            (signal.SIGINT, signal.default_int_handler),
        ):
            try:
                loop.remove_signal_handler(sig)
            except NotImplementedError:
                signal.signal(sig, default)

    def _end_on_signal(self) -> None:
        """Remember that the process was told to end, also when a stop is under way already."""
        self.signalled = True
        self.request_shutdown()

    def request_shutdown(self) -> None:
        """Stop claiming tasks; ``run`` returns once the active ones are done or cancelled."""
        if not self._running:
            return  # Already shutting down
        logger.info("shutdown_requested")
        self._running = False

    async def _drain_active_tasks(self, timeout: float) -> None:
        """Wait for active tasks to finish, then cancel stragglers.

        Args:
            timeout: Maximum seconds to wait for in-flight tasks.

        """
        if not self._active_tasks:
            return

        logger.info("draining_active_tasks", count=len(self._active_tasks))

        tasks = list(self._active_tasks.values())
        done, pending = await asyncio.wait(tasks, timeout=timeout)

        if pending:
            logger.warning("cancelling_remaining_tasks", count=len(pending))
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        logger.info(
            "drain_complete",
            completed=len(done),
            cancelled=len(pending),
        )

    # ------------------------------------------------------------------
    # Self-healing reconciliation
    # ------------------------------------------------------------------

    async def _startup_reconcile(self) -> None:
        """Run one reconciliation pass across all configured queues.

        Called once by ``run()`` before the poll loop starts so that
        orphan IDs or abandoned tasks left behind by a previous worker
        instance get cleaned up immediately. Each queue is reconciled
        independently; per-queue errors are logged and do not stop
        reconciliation of the remaining queues.

        When ``_queue_client`` is None (pre-factory injection), the
        method is a no-op — the reconciler needs the typed client
        for heartbeat/atomic-complete access.
        """
        if self._queue_client is None:
            logger.info("startup_reconcile_skipped", reason="no_queue_client")
            return

        for queue_name, config in self.queues_config.items():
            try:
                stats = await reconcile_queue(
                    client=self._queue_client,
                    queue_name=queue_name,
                    max_tries=config["max_tries"],
                    timeout_seconds=reconciler_cutoff_seconds(config.get("timeout")),
                )
                if stats.total() > 0:
                    logger.warning(
                        "startup_reconcile_complete",
                        queue=queue_name,
                        **stats.to_dict(),
                    )
                else:
                    logger.info("startup_reconcile_clean", queue=queue_name)
            except Exception as exc:
                logger.exception(
                    "startup_reconcile_error",
                    queue=queue_name,
                    error=str(exc),
                )

    async def _reconcile_loop(self) -> None:
        """Periodically run reconcile_queue for all configured queues.

        Runs until ``_running`` is set to False. Intended to be started
        as an asyncio task alongside the main pollers in ``run()``.
        Per-queue errors are logged and the loop continues — a transient
        Valkey blip should not permanently disable reconciliation.
        """
        if self._queue_client is None:
            logger.info("reconcile_loop_skipped", reason="no_queue_client")
            return

        while self._running:
            try:
                await asyncio.sleep(self._reconcile_interval_seconds)
            except asyncio.CancelledError:
                return

            for queue_name, config in self.queues_config.items():
                # mypy narrows self._running to True inside the while-loop, but
                # _stop() can flip it during the await above. Re-check defensively.
                if not self._running:  # type: ignore[unreachable]
                    return  # type: ignore[unreachable]
                try:
                    stats = await reconcile_queue(
                        client=self._queue_client,
                        queue_name=queue_name,
                        max_tries=config["max_tries"],
                        timeout_seconds=reconciler_cutoff_seconds(config.get("timeout")),
                    )
                    if stats.total() > 0:
                        logger.warning(
                            "periodic_reconcile_found_tasks",
                            queue=queue_name,
                            **stats.to_dict(),
                        )
                except Exception as exc:
                    logger.exception(
                        "periodic_reconcile_error",
                        queue=queue_name,
                        error=str(exc),
                    )
