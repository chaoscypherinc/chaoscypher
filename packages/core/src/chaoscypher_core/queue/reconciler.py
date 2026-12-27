# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Queue self-healing reconciler.

Scans queue:{queue}:running for orphan or abandoned task IDs and
recovers them per handler policy, then looks for queued tasks that sit in
neither set. The classification matrix (orphan /
timed-out / healthy / abandoned) and its rationale live in
:func:`reconcile_queue`'s docstring below.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.queue.client import task_priority
from chaoscypher_core.queue.utils import iso_now as _iso_now
from chaoscypher_core.utils.id import generate_id


if TYPE_CHECKING:
    from chaoscypher_core.queue.client import QueueClient

logger = structlog.get_logger(__name__)

# Owner-checked pass-lock release: only the holder that SET the token may
# DEL the key, so a pass that overran its TTL cannot release a successor's
# lock.
_UNLOCK_IF_OWNER = (
    "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"
)

# The stranded sweep reads every task hash, so it runs at most this often per
# queue however many callers reconcile.
_STRANDED_SWEEP_SECONDS = 60

# How long a queued task must be seen in neither set before it is requeued. The
# worker's claim takes a few round trips; this is far longer.
_STRANDED_GRACE_SECONDS = 30


@dataclass
class ReconcileStats:
    """Counters produced by a single reconciliation pass.

    Attributes:
        recovered_orphans: Tasks with an ID in the running set but no
            backing hash — removed as orphans.
        recovered_crashed: Tasks abandoned by a crashed worker that
            were requeued (retry_on_crash=True, attempts < max_tries).
        failed_unrecoverable: Tasks abandoned by a crashed worker that
            were marked failed (retry_on_crash=False or attempts
            exhausted).
        recovered_stranded: Queued tasks found in neither the pending nor
            the running set that were put back into pending.
    """

    recovered_orphans: int = 0
    recovered_crashed: int = 0
    failed_unrecoverable: int = 0
    recovered_stranded: int = 0

    def total(self) -> int:
        """Total number of tasks acted on in this pass."""
        return (
            self.recovered_orphans
            + self.recovered_crashed
            + self.failed_unrecoverable
            + self.recovered_stranded
        )

    def merge(self, other: ReconcileStats) -> None:
        """Accumulate counts from another ReconcileStats into this one."""
        self.recovered_orphans += other.recovered_orphans
        self.recovered_crashed += other.recovered_crashed
        self.failed_unrecoverable += other.failed_unrecoverable
        self.recovered_stranded += other.recovered_stranded

    def to_dict(self) -> dict[str, int]:
        """Serialize for JSON API responses and Valkey persistence."""
        return {
            "recovered_orphans": self.recovered_orphans,
            "recovered_crashed": self.recovered_crashed,
            "failed_unrecoverable": self.failed_unrecoverable,
            "recovered_stranded": self.recovered_stranded,
        }


def _recovery_counters_key(queue_name: str) -> str:
    """Valkey hash key where persistent recovery counters live.

    Kept separate from ``queue:{queue}:stats`` (which is already used
    by the queue monitor for LLM cost tracking) to avoid field name
    collisions.
    """
    return f"queue:{queue_name}:recovery_counters"


async def _persist_counters(client: QueueClient, queue_name: str, stats: ReconcileStats) -> None:
    """Accumulate reconciliation counters into the persistent hash.

    Called by every reconcile_queue invocation so counters accumulate
    across worker restarts AND across the different reconciler call
    sites (worker startup, worker periodic loop, Cortex safety net,
    admin API). No-op when nothing was recovered.
    """
    if stats.total() == 0 or client.client is None:
        return
    stats_key = _recovery_counters_key(queue_name)
    for field, value in stats.to_dict().items():
        if value > 0:
            await client.client.hincrby(stats_key, field, value)


async def reconcile_queue(
    client: QueueClient,
    queue_name: str,
    *,
    max_tries: int = 5,
    timeout_seconds: int | None = None,
) -> ReconcileStats:
    """Run one reconciliation pass over a queue's running set and its lost tasks.

    For each task ID in queue:{queue}:running, classify as:

    - orphan: hash missing AND heartbeat missing -> SREM, count as orphan
    - timed_out: hash present, started_at + timeout_seconds < now -> abandon
      (regardless of heartbeat liveness — catches event-loop hangs that keep
      the heartbeat firing while the actual work stalls)
    - healthy: hash present AND heartbeat present AND not timed out -> skip
    - abandoned: hash present but heartbeat missing -> recover per policy

    Then, at most once a minute, put back queued tasks that are in neither the
    pending nor the running set (:func:`_requeue_stranded`).

    Args:
        client: QueueClient instance (must have a live Valkey connection).
        queue_name: Queue name ("llm" or "operations").
        max_tries: Max retry attempts before giving up on a task.
        timeout_seconds: Absolute upper bound on task run time in seconds.
            When set, a task whose ``started_at`` is older than this
            threshold is classified as abandoned even if its heartbeat key
            is still present. Pass ``None`` (default) to disable the check
            and rely solely on heartbeat liveness.

            This is a *cutoff*, not the worker's timeout: it must clear the
            deadline the worker actually enforces, or this heartbeat-blind
            branch requeues live tasks into a second worker. Build it with
            ``worker_timeouts.reconciler_cutoff_seconds`` over the effective
            (``workers.yaml``-aware) timeout — never a bare settings default.

    Returns:
        ReconcileStats with per-category counters.
    """
    stats = ReconcileStats()
    if client.client is None:
        logger.warning("reconcile_skipped_no_client", queue=queue_name)
        return stats

    # Cross-invocation pass lock (SET NX). reconcile_queue runs from three
    # unsynchronized callers (worker startup, worker periodic loop, Cortex
    # lifespan safety net); two overlapping passes can requeue a task another
    # worker just re-claimed (the requeue no longer bumps ``attempts`` —
    # #599 — so the budget itself is safe). The TTL bounds one pass so a crashed holder
    # cannot block reconciliation forever; a caller that loses the lock
    # simply skips its pass — the winner covers the same running set.
    lock_key = f"queue:{queue_name}:reconcile_lock"
    lock_token = generate_id()
    acquired = await client.client.set(
        lock_key,
        lock_token,
        nx=True,
        ex=client._reconcile_lock_ttl,  # noqa: SLF001 - reconciler composes the client's private config surface
    )
    if not acquired:
        logger.debug("reconcile_pass_already_running", queue=queue_name)
        return stats

    try:
        # Pre-compute the cutoff once for the whole pass so all tasks in the
        # same reconciliation cycle share a consistent reference point.
        cutoff: datetime | None = None
        if timeout_seconds is not None:
            cutoff = datetime.now(UTC) - timedelta(seconds=timeout_seconds)

        running_key = f"queue:{queue_name}:running"
        task_ids = await client.client.smembers(running_key)

        for raw_id in task_ids:
            task_id = raw_id.decode() if isinstance(raw_id, bytes) else raw_id

            hash_exists = bool(await client.client.exists(f"queue:task:{task_id}"))
            heartbeat_exists = bool(await client.client.exists(f"queue:task:{task_id}:heartbeat"))

            if not hash_exists and not heartbeat_exists:
                # Orphan: ID with no backing data
                await client.client.srem(running_key, task_id)
                stats.recovered_orphans += 1
                logger.warning(
                    "task_recovered",
                    task_id=task_id,
                    queue=queue_name,
                    reason="orphan",
                    action="removed",
                )
                continue

            # Absolute timeout check: fetch the hash to read started_at.
            # This runs regardless of heartbeat status so that event-loop hangs
            # that keep the heartbeat alive are still caught.
            if hash_exists and cutoff is not None:
                raw_hash = await client.client.hgetall(f"queue:task:{task_id}")
                task_hash: dict[str, str] = {
                    (k.decode() if isinstance(k, bytes) else k): (
                        v.decode() if isinstance(v, bytes) else v
                    )
                    for k, v in raw_hash.items()
                }
                started_at_str = task_hash.get("started_at", "")
                if started_at_str:
                    try:
                        started_at = datetime.fromisoformat(started_at_str)
                    except ValueError:
                        started_at = None
                    if started_at is not None and started_at < cutoff:
                        logger.warning(
                            "task_abandoned_timeout",
                            task_id=task_id,
                            queue=queue_name,
                            started_at=started_at_str,
                            timeout_seconds=timeout_seconds,
                        )
                        await _handle_abandoned(
                            client=client,
                            queue_name=queue_name,
                            task_id=task_id,
                            max_tries=max_tries,
                            stats=stats,
                        )
                        continue

            if hash_exists and heartbeat_exists:
                # Healthy: hash present, heartbeat alive, not timed out
                continue

            # Remaining case — hash_exists AND NOT heartbeat_exists — is
            # the "abandoned" classification: worker crashed or handler hung
            # long enough for the heartbeat key's TTL to expire.
            if hash_exists and not heartbeat_exists:
                await _handle_abandoned(
                    client=client,
                    queue_name=queue_name,
                    task_id=task_id,
                    max_tries=max_tries,
                    stats=stats,
                )

        try:
            stats.recovered_stranded = await _requeue_stranded(client, queue_name)
        except Exception:
            # The running set is already recovered; keep its counts.
            logger.exception("stranded_task_sweep_failed", queue=queue_name)

        # Persist counters so every reconciler call site (startup, periodic,
        # Cortex safety net, admin API) contributes to the long-term trend.
        await _persist_counters(client, queue_name, stats)

        return stats
    finally:
        await client.client.eval(_UNLOCK_IF_OWNER, 1, lock_key, lock_token)


async def _requeue_stranded(client: QueueClient, queue_name: str) -> int:
    """Put queued tasks that sit in neither set back into pending.

    The worker takes a task out of pending before it adds it to running, and
    puts one whose retry time has not come back in a second step. A kill or a
    dropped connection between the two leaves a hash reading ``queued`` that
    the running-set scan above never sees, and that every "is it still queued?"
    check counts as alive.

    The hashes are read before the sets, so a task enqueued during the scan is
    in pending by the time pending is read. What is left is only a candidate:
    ``requeue_stranded.lua`` decides on the state at that moment, and only for
    a task that stayed a candidate for the grace period.

    Returns:
        How many tasks were requeued.
    """
    valkey = client.client
    if valkey is None or not await valkey.set(
        f"queue:{queue_name}:stranded_sweep", "1", nx=True, ex=_STRANDED_SWEEP_SECONDS
    ):
        return 0

    candidates = {
        task_id: float(record["priority"])
        async for task_id, record in client._iter_task_records()  # noqa: SLF001 - the shared task scan
        if record.get("queue") == queue_name and record.get("status") == "queued"
    }
    placed = [
        *await valkey.zrange(f"queue:{queue_name}:pending", 0, -1),
        *await valkey.smembers(f"queue:{queue_name}:running"),
    ]
    for raw_id in placed:
        candidates.pop(raw_id.decode() if isinstance(raw_id, bytes) else raw_id, None)

    # A task that found its way back starts a new wait if it is ever lost again.
    seen_key = f"queue:{queue_name}:stranded"
    seen = {k.decode() if isinstance(k, bytes) else k for k in await valkey.hkeys(seen_key)}
    if settled := seen - candidates.keys():
        await valkey.hdel(seen_key, *settled)

    requeued = 0
    now = time.time()
    for task_id, priority in candidates.items():
        if await client.requeue_stranded_task(
            queue_name, task_id, priority, now=now, grace_seconds=_STRANDED_GRACE_SECONDS
        ):
            requeued += 1
            logger.warning(
                "task_recovered",
                task_id=task_id,
                queue=queue_name,
                reason="stranded",
                action="requeued",
            )
    return requeued


async def _handle_abandoned(
    *,
    client: QueueClient,
    queue_name: str,
    task_id: str,
    max_tries: int,
    stats: ReconcileStats,
) -> None:
    """Recover or fail a task abandoned by a crashed worker.

    Consults the handler's retry_on_crash flag via
    QueueClient.get_retry_policy. If the handler opted in AND the task
    hasn't exceeded max_tries, the task is requeued (reset status,
    re-added to pending sorted set). Otherwise it's marked failed with
    error_type=worker_crashed.

    Args:
        client: QueueClient with a live Valkey connection.
        queue_name: Queue name.
        task_id: Abandoned task ID.
        max_tries: Retry budget from queue config.
        stats: Mutable stats accumulator.
    """
    if client.client is None:
        return

    running_key = f"queue:{queue_name}:running"
    task_key = f"queue:task:{task_id}"

    raw = await client.client.hgetall(task_key)
    task = {
        (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
        for k, v in raw.items()
    }
    operation = task.get("operation", "")
    attempts = int(task.get("attempts", "0"))
    priority = float(task_priority(task.get("priority")))

    retry_allowed = client.get_retry_policy(queue_name, operation)

    if retry_allowed and attempts < max_tries:
        # Requeue as ONE atomic Lua move (reset hash + PERSIST + ZADD
        # pending + SREM running). The old zadd-then-srem sequence left a
        # window where a transient srem failure stranded the task in BOTH
        # sets — a worker could pull it from pending while the next cycle
        # requeued it again (duplicate execution). A transient error during
        # the move leaves the task in the running set for the next cycle.
        # The script refuses if the task finished while being classified —
        # then the stale running-set entry is simply dropped.
        #
        # The move does NOT touch `attempts`. The budget is charged once
        # per dispatch by the worker at claim time, so `attempts` above is
        # already the number of dispatches spent and requeuing here must
        # not charge a second unit (it did until 2026-09-17, halving the
        # effective budget for every crash-recovery cycle).
        try:
            outcome = await client.requeue_task_atomic(queue_name, task_id, priority)
        except Exception:
            logger.exception(
                "reconciler_requeue_failed",
                task_id=task_id,
                queue=queue_name,
                attempts=attempts,
            )
            return  # task left in the running set; next reconcile retries

        if outcome == "__ok__":
            stats.recovered_crashed += 1
            logger.warning(
                "task_recovered",
                task_id=task_id,
                queue=queue_name,
                reason="worker_crashed",
                action="requeued",
                attempts=attempts,
            )
        else:
            # "__missing__" or a terminal status — nothing to requeue;
            # clear the dangling running-set entry.
            await client.client.srem(running_key, task_id)
            logger.info(
                "reconciler_requeue_skipped",
                task_id=task_id,
                queue=queue_name,
                outcome=outcome,
            )
    else:
        # Fail permanently — mark-failed + SREM + dead-letter retention TTL
        # in one guarded write (default 14 days retention; configurable via
        # TimeoutSettings.failed_result_ttl). Guarded so a task that
        # completed while being classified keeps its status (the old
        # srem-before-write ordering could leak a half-written hash when
        # the terminal write failed after the srem — 2026-06-14 finding).
        outcome = await client.guarded_status_write(
            task_id,
            new_status="failed",
            allowed_from=("running", "queued", "failed"),
            extra_fields={
                "error": (
                    "Worker crashed or handler hung — recovery policy denies retry"
                    if not retry_allowed
                    else f"Worker crashed after {attempts} attempts (max {max_tries})"
                ),
                "error_type": "worker_crashed",
                "completed_at": _iso_now(),
            },
            remove_from=running_key,
            removal="srem",
            expire_seconds=client.failed_result_ttl,
        )
        if outcome == "__ok__":
            stats.failed_unrecoverable += 1
            logger.warning(
                "task_recovered",
                task_id=task_id,
                queue=queue_name,
                reason="worker_crashed",
                action="failed",
                attempts=attempts,
                retry_allowed=retry_allowed,
            )
        else:
            # Completed/cancelled (or vanished) in the window — drop the
            # stale running-set entry and leave the terminal state alone.
            await client.client.srem(running_key, task_id)
            logger.info(
                "reconciler_terminal_fail_skipped",
                task_id=task_id,
                queue=queue_name,
                outcome=outcome,
            )
