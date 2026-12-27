# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Chunk Extraction Tasks Lifecycle Mixin.

Provides status transitions, progress tracking, LLM I/O tracking,
and timing statistics for chunk extraction tasks.
"""

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import structlog
from sqlalchemy import delete as sqla_delete
from sqlalchemy import func
from sqlalchemy import update as sqla_update
from sqlalchemy.orm import load_only
from sqlmodel import select

from chaoscypher_core.adapters.sqlite.mixins._extraction_job_query_base import (
    ExtractionJobQueryBase,
)
from chaoscypher_core.adapters.sqlite.models import (
    ChunkExtractionAttempt,
    ChunkExtractionJob,
    ChunkExtractionTask,
    SourceRow,
)
from chaoscypher_core.exceptions import ConflictError, NotFoundError
from chaoscypher_core.utils.id import generate_id


logger = structlog.get_logger(__name__)


_ATTEMPT_BOOKKEEPING: frozenset[str] = frozenset(
    {"id", "chunk_task_id", "attempt_number", "snapshotted_at"}
)
"""Columns of an attempt row that describe the snapshot itself, not the try it keeps."""

ATTEMPT_SNAPSHOT_FIELDS: tuple[str, ...] = tuple(
    name for name in ChunkExtractionAttempt.model_fields if name not in _ATTEMPT_BOOKKEEPING
)
"""The chunk-task columns a rerun copies into the attempt history, then resets on the task.

Derived from :class:`ChunkExtractionAttempt`, so a column added to the
attempt row is snapshotted and wiped without a second list to keep in step
(until audit wave 6 both were hand-written, and ``decode_fallback`` was in
neither: the history dropped it and a rerun started on the old rung).
"""

_ATTEMPT_SNAPSHOT_RESET: dict[str, Any] = {
    name: ChunkExtractionTask.model_fields[name].get_default(call_default_factory=True)
    for name in ATTEMPT_SNAPSHOT_FIELDS
}
"""What a rerun resets each snapshotted task column to: the column's default (None or 0)."""


class ChunkTasksLifecycleMixin(ExtractionJobQueryBase):
    """Mixin providing lifecycle and status transition operations for chunk tasks.

    Handles queuing, starting, completing, failing tasks, as well as
    progress summaries, timing statistics, and LLM I/O tracking.

    ``get_extraction_job`` is inherited from ``ExtractionJobQueryBase``.
    ``update_chunk_task`` still comes from the sibling ``ChunkTasksCRUDMixin``
    via the composed adapter class; declared here for type-checking only.
    """

    # -- Declared for type-checking; implemented by sibling mixin --
    def update_chunk_task(self, task_id: str, updates: dict[str, Any]) -> None:
        """Update chunk task fields (provided by ChunkTasksCRUDMixin)."""

    # -- Status transition methods --

    def mark_chunk_task_queued(self, task_id: str, queue_task_id: str) -> None:
        """Mark chunk task as queued with queue task ID.

        Args:
            task_id: Task identifier
            queue_task_id: Queue task ID
        """
        self.update_chunk_task(
            task_id,
            {
                "status": "queued",
                "queue_task_id": queue_task_id,
                "queued_at": datetime.now(UTC),
            },
        )

    def mark_chunk_tasks_queued_batch(self, task_queue_pairs: list[tuple[str, str]]) -> None:
        """Mark multiple chunk tasks as queued in a single transaction.

        Args:
            task_queue_pairs: List of (task_id, queue_task_id) tuples.
        """
        if not task_queue_pairs:
            return

        self._ensure_connected()
        now = datetime.now(UTC)
        task_ids = [pair[0] for pair in task_queue_pairs]
        queue_map = dict(task_queue_pairs)

        statement = select(ChunkExtractionTask).where(ChunkExtractionTask.id.in_(task_ids))
        tasks = list(self.session.exec(statement).all())

        for task in tasks:
            task.status = "queued"
            task.queue_task_id = queue_map[task.id]
            task.queued_at = now
            self.session.add(task)

        self._maybe_commit()

    def start_chunk_task(self, task_id: str) -> None:
        """Mark chunk task as running.

        Args:
            task_id: Task identifier
        """
        self.update_chunk_task(
            task_id,
            {
                "status": "running",
                "started_at": datetime.now(UTC),
            },
        )

    def complete_chunk_task(
        self,
        task_id: str,
        raw_entities: list[dict] | None = None,
        raw_relationships: list[dict] | None = None,
        invalid_relationship_count: int = 0,
    ) -> None:
        """Mark chunk task as completed with results.

        Args:
            task_id: Task identifier
            raw_entities: Extracted entities from this chunk
            raw_relationships: Extracted relationships from this chunk
            invalid_relationship_count: Number of relationships skipped due to invalid indices
        """
        entities = raw_entities or []
        relationships = raw_relationships or []

        self.update_chunk_task(
            task_id,
            {
                "status": "completed",
                "completed_at": datetime.now(UTC),
                "raw_entities": entities,
                "raw_relationships": relationships,
                "entity_count": len(entities),
                "relationship_count": len(relationships),
                "invalid_relationship_count": invalid_relationship_count,
            },
        )

    def fail_chunk_task(
        self,
        task_id: str,
        error_message: str,
        error_type: str = "unknown",
        *,
        attempt: int,
    ) -> int:
        """Guarded failure: mark the chunk task failed, once for each attempt.

        A completed row holds the chunk's entities, and the finalizer reads
        completed rows only, so a late error of a second delivery must not
        take them away. Nor may it fail a chunk another delivery already
        failed or requeued for its next attempt.

        Args:
            task_id: Task identifier
            error_message: Error description
            error_type: Error category
            attempt: The row's ``retry_count`` as the caller read it.

        Returns:
            Number of rows updated. 0: the row does not exist, or another
            delivery completed, failed or requeued it, and the caller MUST NOT
            count a failed chunk.
        """
        self._ensure_connected()
        result = self.session.execute(
            sqla_update(ChunkExtractionTask)
            .where(ChunkExtractionTask.id == task_id)
            .where(ChunkExtractionTask.status.not_in(("completed", "failed")))
            .where(ChunkExtractionTask.retry_count == attempt)
            .values(
                status="failed",
                completed_at=datetime.now(UTC),
                error_message=error_message,
                error_type=error_type,
                retry_count=attempt + 1,
            )
        )
        self._maybe_commit()

        rows = int(result.rowcount or 0)
        if rows == 0:
            logger.warning("chunk_task_fail_refused", task_id=task_id, attempt=attempt)
        return rows

    def requeue_chunk_task(
        self,
        task_id: str,
        *,
        attempt: int,
        error_message: str,
        updates: dict[str, Any] | None = None,
    ) -> int:
        """Guarded requeue: put the chunk task back to ``queued`` for its next attempt.

        One conditional UPDATE, so of two deliveries of one attempt only one
        requeues it, and a completed row is never asked again.

        Args:
            task_id: Task identifier.
            attempt: The row's ``retry_count`` as the caller read it.
            error_message: Why the attempt ended.
            updates: Further columns to write with it.

        Returns:
            Number of rows updated. 0: another delivery completed or requeued
            the chunk, and the caller MUST NOT queue it.
        """
        self._ensure_connected()
        result = self.session.execute(
            sqla_update(ChunkExtractionTask)
            .where(ChunkExtractionTask.id == task_id)
            .where(ChunkExtractionTask.status != "completed")
            .where(ChunkExtractionTask.retry_count == attempt)
            .values(
                status="queued",
                queue_task_id=None,
                retry_count=attempt + 1,
                error_message=error_message,
                **(updates or {}),
            )
        )
        self._maybe_commit()

        rows = int(result.rowcount or 0)
        if rows == 0:
            logger.warning("chunk_task_requeue_refused", task_id=task_id, attempt=attempt)
        return rows

    # -- Progress and summary methods --

    def get_chunk_tasks_summary(self, job_id: str) -> dict[str, Any]:
        """Get aggregated summary of chunk tasks for a job.

        Args:
            job_id: Parent job identifier

        Returns:
            Summary with counts by status, total entities/relationships
        """
        self._ensure_connected()
        # Single GROUP BY aggregate (the sources_citations.py precedent) —
        # hydrating full ORM rows here dragged raw_entities /
        # raw_entity_embeddings / llm_response_json across the wire just to
        # count statuses and sum two integers.
        statement = (
            select(
                ChunkExtractionTask.status,
                func.count(),
                func.coalesce(func.sum(ChunkExtractionTask.entity_count), 0),
                func.coalesce(func.sum(ChunkExtractionTask.relationship_count), 0),
            )
            .where(ChunkExtractionTask.job_id == job_id)
            .group_by(ChunkExtractionTask.status)
        )
        rows = self.session.exec(statement).all()

        summary: dict[str, Any] = {
            "total": 0,
            "by_status": {
                "pending": 0,
                "queued": 0,
                "running": 0,
                "completed": 0,
                "failed": 0,
            },
            "total_entities": 0,
            "total_relationships": 0,
        }

        by_status = cast("dict[str, int]", summary["by_status"])
        for status, count, entity_sum, relationship_sum in rows:
            summary["total"] += count
            by_status[status] = by_status.get(status, 0) + count
            summary["total_entities"] += entity_sum
            summary["total_relationships"] += relationship_sum

        return summary

    def get_failed_chunk_tasks(self, job_id: str) -> list[dict[str, Any]]:
        """Get failed chunk tasks for retry.

        Args:
            job_id: Parent job identifier

        Returns:
            List of failed tasks that can be retried
        """
        self._ensure_connected()
        statement = (
            select(ChunkExtractionTask)
            .where(ChunkExtractionTask.job_id == job_id)
            .where(ChunkExtractionTask.status == "failed")
        )

        results = self.session.exec(statement)
        tasks = results.all()

        # Filter to tasks that haven't exceeded max retries
        retryable = [t for t in tasks if t.retry_count < t.max_retries]

        return self._entities_to_dicts(retryable)

    def get_running_chunk_task(self, job_id: str) -> dict[str, Any] | None:
        """Get the currently running chunk task for a job.

        Args:
            job_id: Parent job identifier

        Returns:
            Dict with running chunk info including retry_count and elapsed time,
            or None if no chunk is currently running.
        """
        self._ensure_connected()
        # load_only the four columns read below — input_text is populated
        # exactly while a task is running, and this is polled by the
        # extraction-status endpoint.
        statement = (
            select(ChunkExtractionTask)
            .options(
                load_only(
                    ChunkExtractionTask.chunk_index,
                    ChunkExtractionTask.retry_count,
                    ChunkExtractionTask.max_retries,
                    ChunkExtractionTask.started_at,
                )
            )
            .where(ChunkExtractionTask.job_id == job_id)
            .where(ChunkExtractionTask.status == "running")
            .order_by(ChunkExtractionTask.started_at.desc())
            .limit(1)
        )

        result = self.session.exec(statement).first()
        if not result:
            return None

        # Calculate elapsed time for this chunk
        elapsed_seconds = None
        if result.started_at:
            now = datetime.now(UTC)
            started = result.started_at
            if started.tzinfo is None:
                started = started.replace(tzinfo=UTC)
            elapsed_seconds = (now - started).total_seconds()

        return {
            "chunk_index": result.chunk_index,
            "retry_count": result.retry_count,
            "max_retries": result.max_retries,
            "started_at": result.started_at.isoformat() if result.started_at else None,
            "elapsed_seconds": elapsed_seconds,
        }

    def get_completed_chunk_results(self, job_id: str) -> list[dict[str, Any]]:
        """Get all completed chunk results for aggregation.

        Args:
            job_id: Parent job identifier

        Returns:
            List of completed tasks with their extraction results
        """
        self._ensure_connected()
        # load_only the columns the finalizer actually consumes. Unlike
        # get_chunk_tasks_by_job, aggregation NEEDS input_text/chunk_sentences/
        # small_chunk_ids;
        # only llm_response_json and other debug columns are skipped.
        statement = (
            select(ChunkExtractionTask)
            .options(
                load_only(
                    ChunkExtractionTask.id,
                    ChunkExtractionTask.job_id,
                    ChunkExtractionTask.database_name,
                    ChunkExtractionTask.chunk_index,
                    ChunkExtractionTask.status,
                    ChunkExtractionTask.raw_entities,
                    ChunkExtractionTask.raw_relationships,
                    ChunkExtractionTask.raw_entity_embeddings,
                    ChunkExtractionTask.input_text,
                    ChunkExtractionTask.chunk_sentences,
                    # Aggregation places each cited sentence in one of the
                    # group's small chunks (citation evidence).
                    ChunkExtractionTask.small_chunk_ids,
                    # EXCLUDE: llm_response_json (multi-MB on book-sized sources)
                )
            )
            .where(ChunkExtractionTask.job_id == job_id)
            .where(ChunkExtractionTask.status == "completed")
            .order_by(ChunkExtractionTask.chunk_index)
        )

        results = self.session.exec(statement)
        return self._entities_to_dicts(results.all())

    def get_completed_chunk_entities(
        self, job_id: str, *, before_chunk_index: int
    ) -> list[dict[str, Any]]:
        """The completed chunk tasks of a job below ``before_chunk_index``, for the known-entities list.

        The queue path rebuilds a chunk task's KNOWN ENTITIES list at its start
        from the groups before it (spec 2026-10-11): only the ``completed``
        rows, ordered by ``chunk_index``, and only the three columns
        ``KnownEntities.add_group`` reads. A lower task still running is not
        waited for; it is simply not in the list.

        Args:
            job_id: Parent job identifier.
            before_chunk_index: The asking task's ``chunk_index``; rows below it are read.

        Returns:
            One ``{"chunk_index", "raw_entities", "raw_relationships"}`` dict per row.
        """
        self._ensure_connected()
        statement = (
            select(ChunkExtractionTask)
            .options(
                load_only(
                    ChunkExtractionTask.chunk_index,
                    ChunkExtractionTask.raw_entities,
                    ChunkExtractionTask.raw_relationships,
                )
            )
            .where(ChunkExtractionTask.job_id == job_id)
            .where(ChunkExtractionTask.status == "completed")
            .where(ChunkExtractionTask.chunk_index < before_chunk_index)
            .order_by(ChunkExtractionTask.chunk_index)
        )
        return [
            {
                "chunk_index": row.chunk_index,
                "raw_entities": row.raw_entities,
                "raw_relationships": row.raw_relationships,
            }
            for row in self.session.exec(statement).all()
        ]

    def get_chunk_tasks_by_job(self, job_id: str) -> list[dict[str, Any]]:
        """Return all chunk tasks for a job, regardless of status.

        Unlike ``get_completed_chunk_results`` (which filters to completed
        only), this returns every task row so callers can inspect in-flight
        state. Used by the finalizer pre-aggregation guard to detect task
        rows that are still mid-flight (pending/queued/running) before
        aggregating results.

        Uses ``load_only`` to exclude large JSON columns (raw_entities,
        raw_relationships, input_text, llm_response_json) since callers
        only need status and id for the guard check.

        Args:
            job_id: Parent job identifier.

        Returns:
            List of all task dicts for the job, ordered by chunk_index.
        """
        self._ensure_connected()
        self.session.expire_all()
        statement = (
            select(ChunkExtractionTask)
            .options(
                load_only(
                    ChunkExtractionTask.id,
                    ChunkExtractionTask.job_id,
                    ChunkExtractionTask.database_name,
                    ChunkExtractionTask.chunk_index,
                    ChunkExtractionTask.status,
                    ChunkExtractionTask.retry_count,
                    ChunkExtractionTask.error_message,
                    # EXCLUDE: raw_entities, raw_relationships, input_text, llm_response_json
                )
            )
            .where(ChunkExtractionTask.job_id == job_id)
            .order_by(ChunkExtractionTask.chunk_index)
        )
        results = self.session.exec(statement)
        return self._entities_to_dicts(results.all())

    # -- Combined lifecycle methods (reduce per-chunk DB writes) --

    def start_chunk_task_with_input(self, task_id: str, input_text: str) -> int:
        """Guarded claim: mark chunk task running + store input. Returns rows affected.

        Combines ``start_chunk_task`` + ``update_chunk_task_input`` into one
        guarded update, halving the DB writes at task start.

        rows=0 means the claim was refused because the row is already
        ``completed``. Caller MUST treat 0 as a no-op — no LLM call, no
        counter bump. This closes the read-then-write gap between
        ``_check_stale_chunk_task``'s ``completed`` short-circuit and this
        claim: the re-delivery paths that reach here (queue reconciler,
        ``SourceRecovery``) can dispatch a chunk that finishes in between.

        ``running`` is deliberately NOT excluded. ``SourceRecovery``
        re-dispatches stale ``running`` rows *without* rewinding their
        status (services/sources/recovery.py — "running zombies whose
        worker died after claiming"), so refusing a ``running`` claim here
        would strand exactly the chunks that path exists to rescue. A live
        concurrent duplicate is therefore still possible on this side; it is
        caught on the completion side by
        ``complete_chunk_task_with_output``, which is what keeps the job
        counters and the finalize claim correct. See ``internal/TODO.md``
        for the open design question.

        Args:
            task_id: Task identifier.
            input_text: The combined content sent to LLM for extraction.

        Returns:
            Number of rows updated: 1 on a successful claim, 0 when the row
            is already ``completed`` or does not exist.
        """
        self._ensure_connected()

        result = self.session.execute(
            sqla_update(ChunkExtractionTask)
            .where(ChunkExtractionTask.id == task_id)
            .where(ChunkExtractionTask.status != "completed")
            .values(
                status="running",
                started_at=datetime.now(UTC),
                input_text=input_text,
                input_text_length=len(input_text),
            )
        )
        self._maybe_commit()

        rows = int(result.rowcount or 0)
        if rows == 0:
            logger.warning("chunk_task_start_claim_refused", task_id=task_id)
        return rows

    def complete_chunk_task_with_output(
        self,
        task_id: str,
        llm_response_json: str,
        llm_duration_ms: int,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        context_window_available: int | None = None,
        raw_entities: list[dict] | None = None,
        raw_entity_embeddings: list[list[float]] | None = None,
        raw_relationships: list[dict] | None = None,
        invalid_relationship_count: int = 0,
        chunk_sentences: list[str] | None = None,
        filtering_log: dict | None = None,
        finish_reason: str | None = None,
        aborted_by_loop: bool | None = None,
        decode_fallback: dict | None = None,
    ) -> int:
        """Guarded completion: store LLM output + mark completed. Returns rows affected.

        Combines ``update_chunk_task_output`` + ``complete_chunk_task`` into one
        guarded update, halving the DB writes at task completion.

        rows=0 means this delivery lost the race: the row is no longer
        ``running`` because another slot already completed (or a rerun reset)
        it. Caller MUST treat 0 as a no-op — **no counter bump, no finalize
        enqueue**. Mirrors ``update_vision_page_guarded``'s contract on the
        sibling vision pipeline.

        This is the guard that keeps ``completed_chunks``/``failed_chunks``
        and the ``finalize_claimed`` claim correct when
        ``OPERATION_RETRY_ON_CRASH[OP_EXTRACT_CHUNK]`` re-delivers a chunk
        that another slot is already executing: without it both runs write
        ``completed`` and both bump the job counter, satisfying the finalize
        predicate one chunk early.

        Args:
            task_id: Task identifier.
            llm_response_json: Raw JSON response from LLM.
            llm_duration_ms: Duration of the LLM call in milliseconds.
            input_tokens: Actual input token count from LLM API.
            output_tokens: Actual output token count from LLM API.
            context_window_available: Context window available at extraction time.
            raw_entities: Extracted entities from this chunk.
            raw_relationships: Extracted relationships from this chunk.
            invalid_relationship_count: Number of relationships skipped.
            raw_entity_embeddings: Cached embeddings (parallel to raw_entities,
                one inner list per entity). Persisted in the same UPDATE as
                raw_entities so a finalize-handler crash doesn't trigger
                re-embedding the aggregated set on retry. Pass ``None`` when
                the embedding service is unavailable; finalize will backfill.
            chunk_sentences: Pre-split sentences from this chunk (reused in finalization).
            filtering_log: Pipeline filtering diagnostics (per-chunk stages).
            finish_reason: Normalized provider finish reason.
                One of ``stop`` / ``length`` / ``content_filter`` /
                ``tool_calls`` / ``error`` / ``unknown``. Persisted on
                the chunk task for per-chunk truncation visibility.
            aborted_by_loop: True when the streaming guard stopped the
                answer because it repeated itself.
                Persisted for per-chunk degenerate-stream visibility.
            decode_fallback: The decoding a retry asked with instead of the
                pinned one (``chunk_failures.DecodeFallback.record``); None
                for a first try.

        Returns:
            Number of rows updated: 1 on a successful completion, 0 when the
            row is no longer ``running`` (lost race) or does not exist.
        """
        self._ensure_connected()
        entities = raw_entities or []
        relationships = raw_relationships or []

        values: dict[str, Any] = {
            # Output fields
            "llm_response_json": llm_response_json,
            "llm_response_length": len(llm_response_json),
            "llm_duration_ms": llm_duration_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "context_window_available": context_window_available,
            # Completion fields
            "status": "completed",
            "completed_at": datetime.now(UTC),
            "raw_entities": entities,
            "raw_entity_embeddings": raw_entity_embeddings,
            "raw_relationships": relationships,
            "entity_count": len(entities),
            "relationship_count": len(relationships),
            "invalid_relationship_count": invalid_relationship_count,
        }
        if chunk_sentences is not None:
            values["chunk_sentences"] = chunk_sentences
        if filtering_log is not None:
            values["filtering_log"] = filtering_log
        # Persist Workstream 8 observability fields. Both tolerate None
        # so legacy callers (and tests) that don't pass them in keep
        # working.
        if finish_reason is not None:
            values["finish_reason"] = finish_reason
        if aborted_by_loop is not None:
            values["aborted_by_loop"] = aborted_by_loop
        if decode_fallback is not None:
            values["decode_fallback"] = decode_fallback

        result = self.session.execute(
            sqla_update(ChunkExtractionTask)
            .where(ChunkExtractionTask.id == task_id)
            .where(ChunkExtractionTask.status == "running")
            .values(**values)
        )
        self._maybe_commit()

        rows = int(result.rowcount or 0)
        if rows == 0:
            logger.warning("chunk_task_completion_lost_race", task_id=task_id)
        return rows

    def set_chunk_task_embeddings(
        self,
        task_id: str,
        embeddings: list[list[float]] | None,
    ) -> None:
        """Backfill raw_entity_embeddings on a previously-completed chunk task.

        Used by the finalize-time backfill loop to fill rows that pre-date
        the schema change (raw_entities present, raw_entity_embeddings NULL).
        Single-column UPDATE; commits immediately so a mid-loop crash
        persists every row written so far.
        """
        self._ensure_connected()
        statement = select(ChunkExtractionTask).where(ChunkExtractionTask.id == task_id)
        task = self.session.exec(statement).first()
        if not task:
            logger.warning("chunk_task_not_found_for_embedding_backfill", task_id=task_id)
            return
        task.raw_entity_embeddings = embeddings  # type: ignore[assignment]
        self.session.add(task)
        self._maybe_commit()

    def orphan_chunk_tasks_outside_range(
        self,
        *,
        job_id: str,
        database_name: str,
        max_chunk_index: int,
    ) -> int:
        """Orphan stale non-terminal chunk task rows at chunk_index >= max_chunk_index.

        Bulk UPDATE that transitions ``status`` to ``orphaned`` for any task in
        the job whose ``chunk_index`` lies beyond the current group set. Used by
        ``_upsert_extraction_tasks`` to clean up after a re-analysis pass that
        produced fewer hierarchical groups than a previous pass on the same job.

        Without this, leftover rows at indices ``>= len(groups)`` stay in
        ``pending``/``queued`` and the SourceRecovery reconciler thrashes them
        every 60 s — eventually flipping the source to
        ``error: recovery_exhausted``. This was the root cause of the loop on
        source fa992140-….

        Terminal rows (``completed``, ``failed``, ``cancelled``, ``orphaned``)
        are deliberately preserved so prior work and prior failure context are
        never trampled.

        Args:
            job_id: Parent extraction job.
            database_name: Active database (defensive scoping; ``job_id`` is
                already unique, but the same predicate appears on sibling
                bulk-update helpers and keeps the SQL shape consistent).
            max_chunk_index: Threshold from the current analysis pass — usually
                ``len(hierarchical_groups)``. Rows with
                ``chunk_index >= max_chunk_index`` are eligible for orphaning.

        Returns:
            Number of rows transitioned to ``orphaned``. Zero is the common case.
        """
        self._ensure_connected()

        stmt = (
            sqla_update(ChunkExtractionTask)
            .where(ChunkExtractionTask.job_id == job_id)
            .where(ChunkExtractionTask.database_name == database_name)
            .where(ChunkExtractionTask.chunk_index >= max_chunk_index)
            .where(ChunkExtractionTask.status.in_(("pending", "queued", "running")))
            .values(
                status="orphaned",
                error_message=(
                    "Stale task: chunk_index beyond current analysis groups "
                    f"(threshold={max_chunk_index})."
                ),
            )
        )
        result = self.session.execute(stmt)
        self._maybe_commit()
        rowcount: int = result.rowcount

        if rowcount:
            logger.info(
                "chunk_tasks_orphaned_outside_range",
                job_id=job_id,
                database_name=database_name,
                max_chunk_index=max_chunk_index,
                orphaned=rowcount,
            )
        return rowcount

    def cleanup_orphaned_chunk_tasks(self, *, older_than_seconds: int) -> int:
        """Delete chunk extraction tasks in 'orphaned' state older than the cutoff.

        Orphaned tasks are created by BE-7's cascade update when an
        ExtractionJob fails with non-terminal tasks still pending/running.
        Without cleanup they accumulate forever.

        The cutoff is applied against ``created_at``. Since orphaned tasks
        are always at least as old as the job failure that produced them,
        using ``created_at`` as the age signal is conservative and correct:
        a task created 7+ days ago that is still orphaned is definitively
        stale. The ``ChunkExtractionTask`` model has no ``updated_at`` column.

        Args:
            older_than_seconds: Delete rows whose created_at is older than
                this many seconds ago. The neuron worker passes
                ``retention_days * 86400``.

        Returns:
            Number of rows deleted.
        """
        self._ensure_connected()

        cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        stmt = (
            sqla_delete(ChunkExtractionTask)
            .where(ChunkExtractionTask.status == "orphaned")
            .where(ChunkExtractionTask.created_at < cutoff)
        )
        result = self.session.execute(stmt)
        self._maybe_commit()

        deleted_count = result.rowcount
        if deleted_count:
            logger.info(
                "orphan_tasks_cleaned",
                deleted_count=deleted_count,
                older_than_seconds=older_than_seconds,
            )
        return deleted_count

    # ------------------------------------------------------------------
    # Rerun support (per-chunk rerun feature, 2026-05-15)
    # ------------------------------------------------------------------

    def reset_chunk_task_for_rerun(self, *, task_id: str, source_id: str) -> int:
        """Snapshot the chunk task into history, wipe it, walk source back.

        Atomic: snapshot + wipe + source-status walk-back happen in one
        transaction. Returns the new attempt_number (1-indexed).

        The commit handler keys idempotency off ``commit_complete`` (not
        status), so this also clears ``commit_complete`` and
        ``commit_completed_at`` on the source.

        Raises:
            NotFoundError: chunk task does not exist.
            ConflictError: chunk task is in pending/queued/running, its job
                was cancelled, or the atomic UPDATE lost a race.

        Args:
            task_id: Chunk extraction task identifier.
            source_id: Parent source identifier (for source.status walk-back).
        """
        self._ensure_connected()

        # 1. Load current row + status guard
        task = self.session.exec(
            select(ChunkExtractionTask).where(ChunkExtractionTask.id == task_id)
        ).first()
        if task is None:
            raise NotFoundError("chunk_task", task_id)
        if task.status in ("pending", "queued", "running"):
            msg = f"chunk {task.chunk_index} is already being processed"
            raise ConflictError(msg)
        # The worker skips every chunk of a cancelled job, and nothing reopens one:
        # the reset would wipe this chunk's result for nothing.
        job_status = self.session.exec(
            select(ChunkExtractionJob.status).where(ChunkExtractionJob.id == task.job_id)
        ).first()
        if job_status == "cancelled":
            msg = "The extraction of this source was cancelled. Extract the source again first."
            raise ConflictError(msg)
        # Captured before the wipe below rewrites the identity-mapped row.
        prior_status = task.status

        # 2. Determine next attempt_number
        max_attempt_row = self.session.exec(
            select(func.coalesce(func.max(ChunkExtractionAttempt.attempt_number), 0)).where(
                ChunkExtractionAttempt.chunk_task_id == task_id
            )
        ).first()
        max_attempt = int(max_attempt_row or 0)
        attempt_number = max_attempt + 1

        # 3. Insert snapshot
        snapshot = ChunkExtractionAttempt(
            id=generate_id("att"),
            chunk_task_id=task_id,
            attempt_number=attempt_number,
            snapshotted_at=datetime.now(UTC),
            **{name: getattr(task, name) for name in ATTEMPT_SNAPSHOT_FIELDS},
        )
        self.session.add(snapshot)
        self.session.flush()

        # 4. Atomic wipe + status guard (rowcount=0 → lost the race)
        result = self.session.execute(
            sqla_update(ChunkExtractionTask)
            .where(ChunkExtractionTask.id == task_id)
            .where(ChunkExtractionTask.status.notin_(("pending", "queued", "running")))
            .values(
                status="pending",
                queued_at=None,
                raw_entity_embeddings=None,
                **_ATTEMPT_SNAPSHOT_RESET,
                retry_count=ChunkExtractionTask.retry_count + 1,
            )
        )
        if result.rowcount == 0:
            msg = f"chunk {task.chunk_index} rerun lost race to concurrent caller"
            raise ConflictError(msg)

        # 5. Walk source.status back. Commit handler keys idempotency off
        # commit_complete (not status), so we MUST clear it for the next
        # commit cycle to run.
        now = datetime.now(UTC)
        self.session.execute(
            sqla_update(SourceRow)
            .where(SourceRow.id == source_id)
            .where(SourceRow.status.in_(("committed", "extracted")))
            .values(
                status="extracting",
                commit_complete=False,
                commit_completed_at=None,
                last_activity_at=now,
            )
        )
        # The source is 'extracting' now (walked back above, or already so in a
        # batch of reruns): its extraction is not complete until the finalizer
        # says so again. ``SourceRecovery`` takes ``extraction_complete`` for a
        # finished source, so with the flag left true a rerun whose enqueue
        # failed was never sent. last_activity_at keeps it from being judged
        # stalled before the queue had its chance.
        self.session.execute(
            sqla_update(SourceRow)
            .where(SourceRow.id == source_id)
            .where(SourceRow.status == "extracting")
            .values(extraction_complete=False, last_activity_at=now)
        )

        # 6. Walk the extraction_job status back. The chunk extraction
        # handler short-circuits when ``job.status in (completed, failed,
        # cancelled)`` — after a finalize cycle the job is ``completed``,
        # so the re-enqueued OP_EXTRACT_CHUNK would skip without doing
        # anything. Reset to ``running`` so the rerun chunk actually
        # runs. Surfaced by the in-process pipeline integration test
        # ``test_journey_chunk_rerun_preserves_graph``. It must be a status
        # of the job lifecycle (pending → running → completed / failed /
        # cancelled): the active-job read, cancel and orphan recovery all
        # key on ``("pending", "running")``, so any other word hides the
        # reopened job from every one of them.
        self.session.execute(
            sqla_update(ChunkExtractionJob)
            .where(ChunkExtractionJob.id == task.job_id)
            .where(ChunkExtractionJob.status.in_(("completed", "failed")))
            .values(status="running")
        )
        # 7. Un-count the prior outcome and release the one-shot finalize
        # claim. Otherwise the rerun's completion pushes completed+failed
        # past total, ``increment_job_completed_and_check``'s claim (spent
        # by the first finalize) matches no row, and no finalize is ever
        # enqueued — the source sits at ``extracting`` indefinitely.
        if prior_status in ("completed", "failed"):
            counter = (
                ChunkExtractionJob.completed_chunks
                if prior_status == "completed"
                else ChunkExtractionJob.failed_chunks
            )
            self.session.execute(
                sqla_update(ChunkExtractionJob)
                .where(ChunkExtractionJob.id == task.job_id)
                .values({counter.key: func.max(counter - 1, 0), "finalize_claimed": False})
            )

        self._maybe_commit()
        return attempt_number

    def list_chunk_attempts(
        self,
        *,
        chunk_task_id: str,
        include_body: bool = False,
    ) -> list[dict[str, Any]]:
        """Return prior extraction attempts for a chunk in attempt-number order.

        By default uses ``load_only`` to project summary columns only,
        keeping the listing query cheap on chunks with many attempts
        (CC003). Pass ``include_body=True`` to also load the heavy JSON
        / text fields (raw_entities, filtering_log, input_text,
        llm_response_json, chunk_sentences).

        Args:
            chunk_task_id: Chunk extraction task identifier.
            include_body: If ``True``, also load the heavy fields.

        Returns:
            Dicts ordered by ``attempt_number ASC``. Empty list if the
            chunk has never been rerun.
        """
        self._ensure_connected()
        summary_cols = (
            ChunkExtractionAttempt.id,
            ChunkExtractionAttempt.chunk_task_id,
            ChunkExtractionAttempt.attempt_number,
            ChunkExtractionAttempt.snapshotted_at,
            ChunkExtractionAttempt.started_at,
            ChunkExtractionAttempt.completed_at,
            ChunkExtractionAttempt.entity_count,
            ChunkExtractionAttempt.relationship_count,
            ChunkExtractionAttempt.invalid_relationship_count,
            ChunkExtractionAttempt.finish_reason,
            ChunkExtractionAttempt.aborted_by_loop,
            ChunkExtractionAttempt.llm_duration_ms,
            ChunkExtractionAttempt.input_tokens,
            ChunkExtractionAttempt.output_tokens,
            ChunkExtractionAttempt.input_text_length,
            ChunkExtractionAttempt.llm_response_length,
            ChunkExtractionAttempt.error_message,
            ChunkExtractionAttempt.error_type,
            ChunkExtractionAttempt.decode_fallback,
        )
        statement = (
            select(ChunkExtractionAttempt)
            .where(ChunkExtractionAttempt.chunk_task_id == chunk_task_id)
            .order_by(ChunkExtractionAttempt.attempt_number)
        )
        if not include_body:
            statement = statement.options(load_only(*summary_cols))
        rows = list(self.session.exec(statement).all())
        return self._entities_to_dicts(rows)

    def get_chunk_attempt(self, attempt_id: str) -> dict[str, Any] | None:
        """Return the full snapshot for one attempt, or None if missing."""
        self._ensure_connected()
        row = self.session.exec(
            select(ChunkExtractionAttempt).where(ChunkExtractionAttempt.id == attempt_id)
        ).first()
        if row is None:
            return None
        return self._entities_to_dicts([row])[0]

    def get_chunk_task_by_job_and_index(
        self,
        *,
        job_id: str,
        chunk_index: int,
        database_name: str,
    ) -> dict[str, Any] | None:
        """Fetch one chunk task by (job_id, chunk_index) within a database."""
        self._ensure_connected()
        row = self.session.exec(
            select(ChunkExtractionTask)
            .where(ChunkExtractionTask.job_id == job_id)
            .where(ChunkExtractionTask.chunk_index == chunk_index)
            .where(ChunkExtractionTask.database_name == database_name)
        ).first()
        if row is None:
            return None
        return self._entities_to_dicts([row])[0]

    def get_chunk_task_by_source_and_index(
        self,
        *,
        source_id: str,
        chunk_index: int,
        database_name: str,
    ) -> dict[str, Any] | None:
        """Fetch the most recent chunk task for (source_id, chunk_index).

        Joins ``chunk_extraction_tasks`` → ``chunk_extraction_jobs`` so the
        per-chunk-rerun path can locate the task without needing the
        ``current_extraction_job_id`` pointer on ``sources`` — that pointer
        is cleared at extraction-complete time, which used to make rerun
        on a committed source impossible (404). Most-recent-job ordering
        handles the multi-job case where ``force_re_extract`` has run.
        """
        self._ensure_connected()
        row = self.session.exec(
            select(ChunkExtractionTask)
            .join(ChunkExtractionJob, ChunkExtractionTask.job_id == ChunkExtractionJob.id)
            .where(ChunkExtractionJob.source_id == source_id)
            .where(ChunkExtractionTask.chunk_index == chunk_index)
            .where(ChunkExtractionTask.database_name == database_name)
            .order_by(ChunkExtractionJob.created_at.desc())
        ).first()
        if row is None:
            return None
        return self._entities_to_dicts([row])[0]
