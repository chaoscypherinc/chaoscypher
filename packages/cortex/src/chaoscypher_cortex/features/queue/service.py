# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Queue Service.

Business logic for queue operations (thin wrapper around queue_client).
"""

import asyncio
from typing import Any

import structlog
from valkey.exceptions import ValkeyError

from chaoscypher_core.constants import (
    CALLER_OPERATIONS,
    OPERATION_QUEUE_ROUTING,
    QUEUE_LLM,
    QUEUE_OPERATIONS,
)
from chaoscypher_core.exceptions import (
    ConflictError,
    ExternalServiceError,
    NotFoundError,
    ValidationError,
)

# Import existing queue client (infrastructure)
from chaoscypher_core.queue import queue_client
from chaoscypher_core.queue.reconciler import (
    ReconcileStats,
    reconcile_queue,
)
from chaoscypher_core.queue.worker_timeouts import (
    reconciler_cutoff_seconds,
    resolve_effective_worker_max_tries,
    resolve_effective_worker_timeout,
)
from chaoscypher_cortex.features.queue.models import (
    CancelAllResponse,
    CancelBatchResponse,
    CancelByMetadataResponse,
    CancelTaskResponse,
    ClearHistoryResponse,
    QueueHealthResponse,
    QueueStatsByName,
    QueueStatsResponse,
    QueueTaskResponse,
    RetryTaskResponse,
    TaskDetailResponse,
    TaskListResponse,
    TaskResultResponse,
)
from chaoscypher_cortex.shared.api.models import PaginationMetadata


logger = structlog.get_logger(__name__)

# How long the health answer waits for Valkey.
_HEALTH_PING_SECONDS = 2.0


class QueueService:
    """Service for queue operations (wraps existing queue_client)."""

    def __init__(self) -> None:
        """Initialize queue service."""
        self.queue_client = queue_client

    def _check_available(self) -> None:
        """Refuse with a 503 when Cortex has no queue client.

        A client whose Valkey went away later fails in the call itself, which
        ``queue_connection_exception_handler`` answers the same way.
        """
        if not self.queue_client.is_available:
            self.queue_client.reconnect_soon()
            reason = (
                "Valkey cannot be reached"
                if self.queue_client.is_enabled
                else "it is switched off in the settings"
            )
            raise ExternalServiceError("Queue", reason)

    async def enqueue_task(
        self,
        queue: str,
        operation: str,
        data: dict[str, Any],
        priority: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> QueueTaskResponse:
        """Queue a task for a caller: one of ``CALLER_OPERATIONS``, in the current database.

        Raises:
            ValidationError: The operation is not one a caller may queue, the queue is not
                the one that runs it, or the payload names another database.
        """
        self._check_available()

        if operation not in CALLER_OPERATIONS:
            msg = (
                f"Operation '{operation}' cannot be queued here. "
                f"Allowed: {', '.join(sorted(CALLER_OPERATIONS))}"
            )
            raise ValidationError(msg, field="operation")
        if queue != OPERATION_QUEUE_ROUTING[operation]:
            msg = f"Operation '{operation}' runs on queue '{OPERATION_QUEUE_ROUTING[operation]}'"
            raise ValidationError(msg, field="queue")

        from chaoscypher_core.app_config import get_settings

        settings = get_settings()
        database = settings.current_database
        metadata = metadata or {}
        for part in (data, metadata):
            if part.get("database_name", database) != database:
                msg = "A task runs in the current database; database_name cannot name another"
                raise ValidationError(msg, field="database_name")

        effective_priority = priority if priority is not None else settings.priorities.background
        task_id = await self.queue_client.enqueue_task(
            queue=queue,
            operation=operation,
            data={**data, "database_name": database},
            priority=effective_priority,
            metadata={**metadata, "database_name": database, "operation_type": operation},
        )
        return QueueTaskResponse(task_id=task_id)

    @staticmethod
    def _slim_task_data(data: Any) -> dict[str, Any]:
        """Project a task's ``data`` payload down to what list views read.

        Kept fields: ``inputs.filename`` / ``inputs.analysis_depth`` (the
        workflow description + detail chips) and ``operations_count`` (the
        bulk-op description). Everything else — LLM ``messages`` arrays,
        chunk text, full operation bodies — stays on the detail endpoint.
        """
        if not isinstance(data, dict):
            return {}
        slim: dict[str, Any] = {}
        inputs = data.get("inputs")
        if isinstance(inputs, dict):
            slim_inputs = {
                key: inputs[key] for key in ("filename", "analysis_depth") if key in inputs
            }
            if slim_inputs:
                slim["inputs"] = slim_inputs
        operations = data.get("operations")
        if isinstance(operations, list):
            slim["operations_count"] = len(operations)
        return slim

    async def list_tasks(
        self,
        page: int = 1,
        page_size: int | None = None,
        queues: list[str] | None = None,
    ) -> TaskListResponse:
        """List recent tasks (canonical {data, pagination} envelope)."""
        from chaoscypher_core.app_config import get_settings

        settings = get_settings()
        effective_page_size = min(
            page_size if page_size is not None else settings.pagination.default_page_size,
            settings.pagination.max_page_size,
        )

        # Switched off, there are no tasks. Unreachable, nobody knows: 503, not "none".
        if self.queue_client.is_enabled:
            self._check_available()
        else:
            return TaskListResponse(
                data=[],
                pagination=PaginationMetadata.for_page(
                    total=0, page=page, page_size=effective_page_size
                ),
                total_in_queue=0,
                queues=queues,
            )

        offset = (page - 1) * effective_page_size

        # The count first: it takes expired ids off the list the page is cut from.
        total = await self.queue_client.get_recent_tasks_count(queues=queues)
        tasks = await self.queue_client.get_recent_tasks(
            limit=effective_page_size, offset=offset, queues=queues
        )
        # List views ship a whitelist of the payload, never the raw blob:
        # for chat_completion tasks ``data`` carries the entire messages
        # array (retrieved chunk text included — routinely 50-200 KB per
        # hash), and both the dashboard activity log and the queue monitor
        # poll 50 rows every 5 s while reading only inputs.filename and
        # the operations count. The single-task detail endpoint keeps the
        # full payload.
        tasks = [{**task, "data": self._slim_task_data(task.get("data"))} for task in tasks]

        # Active-tasks counter (queued + running across matched queues),
        # not a pagination metric — surfaced as a sibling for the UI's
        # "N tasks in queue" indicator. On a stats failure the count is
        # UNKNOWN: return None rather than a fabricated stand-in (the old
        # page-row-count fallback capped the value at page_size, making a
        # deep backlog look nearly drained during a Valkey hiccup).
        total_in_queue: int | None
        try:
            all_stats = await self.queue_client.get_all_stats()
            active = 0
            for stat in all_stats:
                if queues is None or stat.get("queue") in queues:
                    active += stat.get("queued", 0) + stat.get("running", 0)
            total_in_queue = active
        except Exception:
            logger.warning(
                "failed_to_get_queue_stats_for_total",
                queues=queues,
                exc_info=True,
            )
            total_in_queue = None

        return TaskListResponse(
            data=[TaskDetailResponse.model_validate(task) for task in tasks],
            pagination=PaginationMetadata.for_page(
                total=total, page=page, page_size=effective_page_size
            ),
            total_in_queue=total_in_queue,
            queues=queues,
        )

    async def get_task(self, task_id: str) -> dict[str, Any]:
        """Get task details."""
        self._check_available()

        task = await self.queue_client.get_task(task_id)
        if not task:
            msg = "Task"
            raise NotFoundError(msg, task_id)
        return task

    async def get_task_result(self, task_id: str) -> TaskResultResponse:
        """Get task result."""
        self._check_available()

        result = await self.queue_client.get_result(task_id)
        if result is None:
            msg = "TaskResult"
            raise NotFoundError(msg, task_id)
        return TaskResultResponse(result=result)

    async def cancel_task(self, task_id: str) -> CancelTaskResponse:
        """Cancel a queued or running task.

        Raises:
            NotFoundError: No such task, or its record vanished meanwhile.
            ValidationError: The task already ended.
        """
        self._check_available()

        # Check if task exists first
        task = await self.queue_client.get_task(task_id)
        if not task:
            msg = "Task"
            raise NotFoundError(msg, task_id)

        if (status := task.get("status")) not in {"queued", "running"}:
            msg = f"Task cannot be cancelled: it is already {status}"
            raise ValidationError(msg)

        # The client answers False only when the record vanished under it.
        if not await self.queue_client.cancel_task(task_id):
            msg = "Task"
            raise NotFoundError(msg, task_id)
        return CancelTaskResponse(status="cancelled")

    async def retry_task(self, task_id: str) -> RetryTaskResponse:
        """Retry a failed task.

        Raises:
            NotFoundError: No such task.
            ValidationError: The task has not failed.
            ConflictError: Another retry of the same task came first.
        """
        self._check_available()

        try:
            new_task_id = await self.queue_client.retry_task(task_id)
            if not new_task_id:
                if await self.queue_client.get_task(task_id):
                    msg = "Task was already retried"
                    raise ConflictError(msg, details={"task_id": task_id})
                raise NotFoundError("Task", task_id)
            return RetryTaskResponse(new_task_id=new_task_id, original_task_id=task_id)
        except ValueError as e:
            raise ValidationError(str(e)) from e

    async def cancel_by_metadata(
        self, metadata: dict[str, Any], queue: str | None = None
    ) -> CancelByMetadataResponse:
        """Cancel all tasks matching metadata."""
        self._check_available()

        cancelled = await self.queue_client.cancel_by_metadata(metadata=metadata, queue=queue)
        return CancelByMetadataResponse(cancelled=cancelled)

    async def cancel_batch(self, task_ids: list[str]) -> CancelBatchResponse:
        """Cancel multiple tasks by ID using fast batch operations."""
        self._check_available()

        if not task_ids:
            return CancelBatchResponse(cancelled_count=0, requested_count=0, failed=[])

        # Use fast batch cancellation
        result = await self.queue_client.cancel_tasks_batch(task_ids)

        return CancelBatchResponse(
            cancelled_count=result["cancelled"],
            requested_count=len(task_ids),
            failed=result["failed"],
        )

    async def cancel_all_tasks(self, queue: str | None = None) -> CancelAllResponse:
        """Cancel all active tasks."""
        self._check_available()

        cancelled = await self.queue_client.cancel_all_tasks(queue=queue)
        return CancelAllResponse(cancelled=cancelled, queue=queue)

    async def clear_task_history(
        self, queue: str | None = None, older_than_hours: int = 0
    ) -> ClearHistoryResponse:
        """Clear completed task history."""
        self._check_available()

        cleared = await self.queue_client.clear_old_completed_tasks(
            queue=queue, older_than_hours=older_than_hours
        )
        return ClearHistoryResponse(cleared=cleared, queue=queue)

    async def get_all_stats(self) -> QueueStatsResponse:
        """Get statistics for all queues; none when queueing is switched off."""
        if not self.queue_client.is_enabled:
            return QueueStatsResponse(queues=[], note="Queueing is switched off in the settings")
        self._check_available()

        stats = await self.queue_client.get_all_stats()
        return QueueStatsResponse(
            queues=[QueueStatsByName.model_validate(stat) for stat in stats],
            note="Queue configuration managed in worker/config.py",
        )

    async def get_queue_stats(self, queue_name: str) -> dict[str, Any]:
        """Get queue statistics; an unknown queue is a NotFoundError, not zeros."""
        self._check_available()

        if queue_name not in {QUEUE_LLM, QUEUE_OPERATIONS}:
            msg = "Queue"
            raise NotFoundError(msg, queue_name)

        return await self.queue_client.get_queue_stats(queue_name)

    async def _valkey_answers(self) -> bool:
        """Ask Valkey itself: a client that connected once does not notice it leave."""
        client = self.queue_client.client
        if not self.queue_client.is_available or client is None:
            self.queue_client.reconnect_soon()
            return False
        try:
            async with asyncio.timeout(_HEALTH_PING_SECONDS):
                await client.ping()
        except (ValkeyError, OSError, TimeoutError) as exc:
            logger.warning("queue_health_ping_failed", error_type=type(exc).__name__)
            return False
        return True

    async def get_health(self) -> QueueHealthResponse:
        """Get queue system health."""
        connected = await self._valkey_answers()
        return QueueHealthResponse(
            status="healthy" if connected else "unavailable",
            enabled=self.queue_client.is_enabled,
            connected=connected,
            system="valkey",
            note="Workers run in separate container. See worker/config.py for concurrency settings.",
        )

    # ------------------------------------------------------------------
    # Self-healing reconciliation
    # ------------------------------------------------------------------

    async def force_reconcile(self, queue_name: str | None = None) -> dict[str, int]:
        """Trigger an immediate reconciliation pass.

        Counter persistence happens inside reconcile_queue itself, so
        this method just delegates and merges across queues.

        Args:
            queue_name: Specific queue name, or None to reconcile all
                configured queues.

        Returns:
            Merged ReconcileStats as a dict. When the queue client is
            not available, returns zero counters without raising.
        """
        if not self.queue_client.is_available:
            self.queue_client.reconnect_soon()
            logger.info("force_reconcile_skipped", reason="queue_unavailable")
            return ReconcileStats().to_dict()

        from chaoscypher_core.app_config import get_settings

        settings = get_settings()
        # Resolved workers.yaml-aware for the same reason the timeout below
        # is: max_tries is an operator-settable workers.yaml key that Neuron
        # forwards into the worker's reconcile passes. Judging the same task
        # against the bare settings default terminally failed work an operator
        # who RAISED the budget still expected to be retried — and the
        # else-branch below is a dead-letter write, not a soft skip.
        default_max_tries = {
            "llm": settings.retries.llm_worker_max_tries,
            "operations": settings.retries.operations_worker_max_tries,
        }
        max_tries_map = {
            q: resolve_effective_worker_max_tries(q, default=default_max_tries_value)
            for q, default_max_tries_value in default_max_tries.items()
        }
        # The reconciler's absolute cutoff must clear the deadline the WORKER
        # enforces — which is the workers.yaml override, not the settings
        # default. A shorter cutoff resets still-running tasks to "queued"
        # (the absolute branch is heartbeat-blind and requeue_atomic.lua
        # refuses only completed/cancelled), handing live work to a second
        # worker. See chaoscypher_core.queue.worker_timeouts.
        default_timeouts = {
            "llm": settings.timeouts.llm_worker_default,
            "operations": settings.timeouts.operations_worker_default,
        }
        timeout_map = {
            q: reconciler_cutoff_seconds(
                resolve_effective_worker_timeout(q, default=default_timeout)
            )
            for q, default_timeout in default_timeouts.items()
        }

        # The registry behind queue_client.queues is populated only by
        # register_handlers, which Cortex never calls — fall back to the
        # canonical queues so the safety net actually reconciles something.
        queues = (
            [queue_name]
            if queue_name
            else (list(self.queue_client.queues) or [QUEUE_LLM, QUEUE_OPERATIONS])
        )
        merged = ReconcileStats()
        for q in queues:
            stats = await reconcile_queue(
                client=self.queue_client,
                queue_name=q,
                max_tries=max_tries_map.get(q, 5),
                timeout_seconds=timeout_map.get(q),
            )
            merged.merge(stats)

        return merged.to_dict()
