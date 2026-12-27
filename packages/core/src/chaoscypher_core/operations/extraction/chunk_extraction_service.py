# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Chunk Extraction Service - chunk task management and LLM extraction calls.

Provides the main ``ChunkExtractionOperationsService`` class that handles:
- Queuing individual chunk extraction tasks on the LLM queue
- Executing single-chunk extraction via AIEntityExtractor
- Stale task detection, cancellation handling, and failure recovery
- Progress tracking and automatic finalization triggering
"""

from __future__ import annotations

import asyncio
import json as _json
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.constants import (
    OP_EXTRACT_CHUNK,
    OP_FINALIZE_EXTRACTION,
    QUEUE_LLM,
)
from chaoscypher_core.operations.extraction.extraction_finalizer import (
    finalize_extraction_handler,
    trigger_next_waiting_extraction,
)
from chaoscypher_core.operations.extraction.extraction_metrics_service import (
    persist_chunk_metrics,
)
from chaoscypher_core.operations.extraction.schemas import (
    validate_raw_entities,
    validate_raw_relationships,
)
from chaoscypher_core.queue import queue_client
from chaoscypher_core.queue.handler_spec import HandlerSpec
from chaoscypher_core.queue.service import provider_wait_seconds
from chaoscypher_core.queue.worker_timeouts import ran_to_deadline


if TYPE_CHECKING:
    from collections.abc import Coroutine

    from chaoscypher_core.adapters.sqlite import SqliteAdapter
    from chaoscypher_core.adapters.sqlite.repos import GraphRepository
    from chaoscypher_core.app_config import Settings

from chaoscypher_core.services.embedding_skips import embed_readable
from chaoscypher_core.services.quality.counters import CounterTally
from chaoscypher_core.services.sources.engine.extraction.chunk_failures import (
    DECODE_FALLBACK_KEY,
    MAX_TIMEOUTS,
    completion_counters,
    decode_fallback,
    decoding_applied,
    degenerate_kind,
    degenerate_output_check,
    is_retryable_chunk_failure,
    ladder_step,
    next_try_record,
    provider_seed_honoured,
    record_decode_fallback,
    timeouts_of,
    token_limit,
)
from chaoscypher_core.services.sources.engine.extraction.extraction_plan import (
    chunk_kwargs_from_config,
)


logger = structlog.get_logger(__name__)

# The minimum-chars threshold for the empty-output retry guard has been
# lifted to ExtractionSettings.empty_output_retry_min_chars (Phase 3,
# CLAUDE.md "zero hardcoded config values"). The guard is applied inside
# ``_extract_chunk_handler`` by reading ``engine_settings.extraction``.


# Keys mirrored 1:1 from the snapshot to ``EngineSettings.extraction`` and
# ``EngineSettings.llm`` when present in the job's extraction_config.
_SNAPSHOT_TO_EXTRACTION_KEYS: tuple[str, ...] = (
    "loop_max_source_type_repeat",
    "loop_max_property_repeat",
    # The KNOWN ENTITIES block's size: one limit for every chunk task of a job.
    "known_entities_limit",
)
_SNAPSHOT_TO_LLM_KEYS: tuple[str, ...] = (
    "extraction_examples_enabled",
    "extraction_examples_max_chars",
)


async def _run_uncancellable[T](
    coro: Coroutine[Any, Any, T],
    *,
    cancellation: asyncio.CancelledError | None = None,
) -> tuple[T, asyncio.CancelledError | None]:
    """Await ``coro`` to completion even when the caller is cancelled.

    ``asyncio.shield`` alone only survives the *first* cancel: the shielded
    await raises and the caller abandons work that keeps running anyway (an
    ``asyncio.to_thread`` hop cannot be cancelled at all). So the shield is
    driven in a loop that records each cancellation instead of propagating
    it, which the caller then re-raises once the work it protected is done.
    The loop terminates because ``coro`` is not cancelled by any of this.

    Only use this for work whose completion is already paid for — a
    committed transaction's result, or the enqueue that spends it — never as
    a general "ignore cancellation" wrapper: every cancel absorbed here
    delays the worker's shutdown or timeout by however long ``coro`` takes.

    Args:
        coro: The coroutine to run to completion.
        cancellation: A cancellation already absorbed by an earlier call,
            carried forward so one ``raise`` at the end covers them all.

    Returns:
        ``(result, cancellation)`` — ``cancellation`` is the last
        ``CancelledError`` absorbed (by this call or carried in), or None.

    Raises:
        Exception: Whatever ``coro`` raised; an absorbed cancellation is
            then dropped, since failed work has nothing to protect.
    """
    task = asyncio.create_task(coro)
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation = exc
    return task.result(), cancellation


def _apply_snapshot_overrides(engine_settings: Any, snapshot: dict[str, Any]) -> Any:
    """Return a copy of ``engine_settings`` with snapshot overrides applied.

    Snapshot version 2 snapshots extraction-time LLM tuning +
    repetition-check limits at job creation. The chunk handler reads
    them here so a mid-job edit to ``settings.yaml`` cannot bleed into
    in-flight chunks. Older snapshots (``snapshot_version`` absent or
    <2) are missing the keys; each ``snapshot.get(key)`` simply
    returns ``None`` and we keep the live setting as the fallback.

    Args:
        engine_settings: The live ``EngineSettings`` instance.
        snapshot: Decoded ``extraction_config`` dict from the job row.

    Returns:
        A new settings instance — either the original (when nothing to
        override) or a ``model_copy`` with the patched sub-models.
    """
    extraction_updates: dict[str, Any] = {}
    for key in _SNAPSHOT_TO_EXTRACTION_KEYS:
        value = snapshot.get(key)
        if value is not None:
            extraction_updates[key] = value
    llm_updates: dict[str, Any] = {}
    for key in _SNAPSHOT_TO_LLM_KEYS:
        value = snapshot.get(key)
        if value is not None:
            llm_updates[key] = value

    if not extraction_updates and not llm_updates:
        return engine_settings

    updates: dict[str, Any] = {}
    if extraction_updates:
        updates["extraction"] = engine_settings.extraction.model_copy(update=extraction_updates)
    if llm_updates:
        updates["llm"] = engine_settings.llm.model_copy(update=llm_updates)
    return engine_settings.model_copy(update=updates)


class ChunkExtractionOperationsService:
    """Service for chunk-based extraction operations on LLM queue.

    Enables per-chunk visibility, parallel scaling, and individual retry
    for document extraction tasks.
    """

    def __init__(
        self,
        graph_repository: GraphRepository | None = None,
        config_manager: Any = None,
        llm_service: Any = None,
        source_repository: Any = None,
    ) -> None:
        """Initialize chunk extraction operations service.

        Args:
            graph_repository: GraphRepository for graph operations.
            config_manager: ConfigManager for settings.
            llm_service: LLMService for AI operations.
            source_repository: SqliteAdapter for storage.

        """
        self.graph_repository = graph_repository
        self.config_manager = config_manager
        self.llm_service = llm_service
        self.source_repository = source_repository

        # Both LLM-queue handlers are idempotent (extract_chunk has a DB
        # short-circuit, finalize_extraction has a status short-circuit) so
        # they opt into retry_on_crash=True.
        #
        # extract_chunk opts OUT of queue-level transient retries because
        # extract_chunk_handler owns its own retry counter (is_retryable +
        # retry_count, see chunk_extraction_handler.py) — letting the queue
        # also retry would multiply hosted LLM calls.
        #
        # finalize_extraction keeps queue-level transient retries ON
        # (default). It only has a domain retry counter for asyncio
        # cancellation; a transient ConnectionError / DB blip raised inline
        # during aggregation, embedding, dedup, or commit has no domain
        # retry budget and would otherwise fail terminally on the first
        # hiccup.
        self.operation_handlers = {
            OP_EXTRACT_CHUNK: HandlerSpec(
                handler=self._extract_chunk_handler,
                retry_on_crash=True,
                retry_on_transient=False,
            ),
            OP_FINALIZE_EXTRACTION: HandlerSpec(
                handler=self._finalize_extraction_handler,
                retry_on_crash=True,
            ),
        }

        logger.info("chunk_extraction_operations_service_initialized")

    def register_handlers(self) -> None:
        """Register extraction operation handlers with LLM queue."""
        queue_client.register_handlers(QUEUE_LLM, self.operation_handlers)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # Queue methods
    # ------------------------------------------------------------------
    async def queue_extract_chunk(
        self,
        chunk_task_id: str,
        job_id: str,
        source_id: str | None,
        database_name: str,
        chunk_index: int,
        hierarchical_group_id: str | None = None,
        small_chunk_ids: list[str] | None = None,
        priority: int = 50,
        delay_seconds: float = 0.0,
    ) -> str:
        """Queue a single chunk for extraction.

        Template data (guidance, examples) is read from the job's
        ``extraction_config`` column by the handler, not passed per-chunk.

        Payload discipline: the chunk text is NOT
        carried in the queue payload. The handler rehydrates it at
        dispatch time by fetching ``small_chunk_ids`` from the DB via
        ``adapter.get_chunks_by_ids(...)``. A combined hierarchical
        group can be many KB — keeping that out of Valkey is a
        material memory win at document scale.

        Args:
            chunk_task_id: Unique task ID (stored in ChunkExtractionTask).
            job_id: Parent extraction job ID.
            source_id: Source under extraction. Stamped into metadata (not
                just data) so ``QueueClient.in_flight_chunk_task_ids`` can
                match this task against a source/database scope — see
                ``services/sources/recovery.py``'s ``_dispatch`` for the
                matching shape. Required (every caller must decide the
                value explicitly — that's the contract this method exists
                to enforce) but nullable: a caller that genuinely has no
                source_id in scope passes ``None`` rather than fabricating
                one, and the in-flight guard just treats this task as "no
                info" like it does on any other lookup miss.
            database_name: Database context.
            chunk_index: Index of this chunk in the document.
            hierarchical_group_id: Reference to hierarchical chunk group.
            small_chunk_ids: IDs of small chunks in this group. The
                handler fetches chunk text for these IDs at dispatch
                time.
            priority: Task priority (0-100).
            delay_seconds: The chunk starts no earlier than this.

        Returns:
            Queue task ID.

        """
        return await queue_client.enqueue_task(
            queue=QUEUE_LLM,
            operation=OP_EXTRACT_CHUNK,
            data={
                "chunk_task_id": chunk_task_id,
                "job_id": job_id,
                "database_name": database_name,
                "chunk_index": chunk_index,
                "hierarchical_group_id": hierarchical_group_id,
                "small_chunk_ids": small_chunk_ids,
            },
            priority=priority,
            metadata={
                "job_id": job_id,
                "chunk_task_id": chunk_task_id,
                "chunk_index": chunk_index,
                "operation_type": OP_EXTRACT_CHUNK,
                "source_id": source_id,
                "database_name": database_name,
            },
            delay_seconds=delay_seconds,
        )

    async def queue_finalize_extraction(
        self,
        job_id: str,
        source_id: str,
        database_name: str,
        generate_embeddings: bool = True,
        file_info: dict[str, Any] | None = None,
        priority: int = 50,
    ) -> str:
        """Queue finalization after all chunks are extracted.

        Args:
            job_id: Extraction job ID.
            source_id: Source file being processed.
            database_name: Database context.
            generate_embeddings: Whether to generate entity embeddings.
            file_info: File information for template suggestions.
            priority: Task priority (0-100).

        Returns:
            Queue task ID.

        """
        return await queue_client.enqueue_task(
            queue=QUEUE_LLM,
            operation=OP_FINALIZE_EXTRACTION,
            data={
                "job_id": job_id,
                "source_id": source_id,
                "database_name": database_name,
                "generate_embeddings": generate_embeddings,
                "file_info": file_info or {},
            },
            priority=priority,
            metadata={
                "job_id": job_id,
                "source_id": source_id,
                "operation_type": OP_FINALIZE_EXTRACTION,
            },
        )

    # ------------------------------------------------------------------
    # Operation handlers
    # ------------------------------------------------------------------
    async def _extract_chunk_handler(  # noqa: PLR0911
        self,
        data: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute single chunk extraction.

        Args:
            data: Task data with chunk content and identifiers.
            metadata: Task metadata.
            task_id: Queue task ID.

        Returns:
            Result dictionary with extracted entities/relationships.

        """
        import time

        from chaoscypher_core.analytics.llm_metrics import LLMMetricsCollector
        from chaoscypher_core.app_config import get_settings
        from chaoscypher_core.app_config.engine_factory import build_engine_settings
        from chaoscypher_core.services.sources.engine.extraction.orchestration import (
            build_group_text,
        )
        from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
            AIEntityExtractor,
        )
        from chaoscypher_core.services.sources.engine.extraction.utils.known_entities import (
            KnownEntities,
            known_entities_from_rows,
        )

        handler_started = time.monotonic()  # about when the worker's deadline began to run
        chunk_task_id = data["chunk_task_id"]
        job_id = data["job_id"]
        database_name = data["database_name"]
        chunk_index = data["chunk_index"]
        small_chunk_ids = data.get("small_chunk_ids") or []

        settings = get_settings()
        engine_settings = build_engine_settings(settings)
        adapter = self.source_repository

        # Stale task detection
        skip_result = _check_stale_chunk_task(adapter, chunk_task_id, job_id, chunk_index)
        if skip_result:
            return skip_result

        # Rehydrate chunk text from the database (Phase 5 Task D —
        # queue payload carries only IDs). The fetch happens AFTER the
        # stale-task check so we do not pay the DB cost for tasks we
        # would skip anyway.
        if not small_chunk_ids:
            logger.warning(
                "extract_chunk_no_small_chunk_ids",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
            )
            return {
                "success": False,
                "skipped": True,
                "reason": "no_small_chunk_ids",
                "chunk_task_id": chunk_task_id,
            }
        fetched_chunks = adapter.get_chunks_by_ids(small_chunk_ids, database_name)
        if len(fetched_chunks) < len(small_chunk_ids):
            logger.warning(
                "extract_chunk_missing_chunk_rows",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                requested=len(small_chunk_ids),
                found=len(fetched_chunks),
            )
            if not fetched_chunks:
                return {
                    "success": False,
                    "skipped": True,
                    "reason": "chunks_not_found",
                    "chunk_task_id": chunk_task_id,
                }
        job = adapter.get_extraction_job(job_id)
        if job is None:
            return {
                "success": False,
                "skipped": True,
                "reason": "job_not_found",
                "chunk_task_id": chunk_task_id,
            }
        if job.get("status") == "cancelled":
            return {
                "success": False,
                "skipped": True,
                "reason": "job_cancelled",
                "chunk_task_id": chunk_task_id,
            }
        source_id = job.get("source_id")

        # The group text the model numbers: the one shared builder, with the
        # same content-exclusion stripping the group planner applied, so a
        # ``sent_ref`` means the same sentence on the queue and CLI paths.
        chunk_content = build_group_text(
            fetched_chunks,
            _job_content_matchers(adapter, job, database_name, engine_settings),
        )

        # Pause guard: runs after the existing job-level short-circuits
        # but before the LLM call. A paused source returns cleanly
        # without touching start_chunk_task_with_input or the
        # AIEntityExtractor.
        if isinstance(source_id, str):
            from chaoscypher_core.operations.pause_guard import check_paused

            pause_check = check_paused(
                source_id=source_id,
                database_name=database_name,
                adapter=adapter,
            )
            if pause_check.paused:
                logger.info(
                    "handler_skipped_paused",
                    handler="_extract_chunk_handler",
                    source_id=source_id,
                    chunk_task_id=chunk_task_id,
                    scope=pause_check.scope,
                    reason=pause_check.reason,
                )
                return {"skipped": "paused"}

        # Read extraction config from job record (preferred), fall back to per-chunk data
        _extraction_config_raw = job.get("extraction_config")
        _extraction_config: dict[str, Any] = (
            _json.loads(_extraction_config_raw) if _extraction_config_raw else {}
        )
        # The per-chunk extractor inputs the planner decided (the shared
        # extraction plan, round-tripped through the job's JSON); the task
        # payload is the legacy fallback for the template strings.
        _chunk_kwargs = chunk_kwargs_from_config(_extraction_config, fallback=data)

        # Workstream 8 (2026-05-07) — read LLM tuning + loop thresholds
        # from the job's snapshot when present, falling back to live
        # settings for legacy jobs (snapshot_version<2 or absent). The
        # snapshot pins values at job-creation time so a mid-job edit
        # to settings.yaml does not drift across in-flight chunks.
        _temperature_override: float | None = _extraction_config.get("extraction_temperature")
        _max_tokens_override: int | None = _extraction_config.get("extraction_max_tokens")
        # A retry after DEGENERATE output asks with another decoding than the
        # pinned one (``chunk_failures.decode_fallback``: the next seed, then a
        # small temperature), recorded on its metrics rows and its stored
        # result. The rung is the one the failure handler stored on the task
        # (``ladder_step``), never the retry count: a transport error retries
        # at the same decoding (audit wave 6).
        _task_row = adapter.get_chunk_task(chunk_task_id)
        _row_retries = _task_row.get("retry_count") if isinstance(_task_row, dict) else 0
        _row_retries = _row_retries if isinstance(_row_retries, int) else 0
        # The delivery token (``_superseded_delivery``): the retry count this
        # delivery started at; a failure or a cancellation is recorded only if
        # the row still says so (audit wave 7: two deliveries of one attempt
        # requeued it twice and climbed two rungs).
        _delivery_token = _row_retries if isinstance(_task_row, dict) else None
        _decode_fallback = decode_fallback(
            ladder_step(_task_row.get("decode_fallback") if isinstance(_task_row, dict) else None),
            seed=getattr(settings.llm, "seed", None),
            temperature=(
                _temperature_override
                if _temperature_override is not None
                else getattr(settings.llm, "extraction_temperature", None)
            ),
            seed_honoured=provider_seed_honoured(settings.llm),
        )
        if _decode_fallback is not None:
            _temperature_override = _decode_fallback.temperature
        # A try before this one ran into the worker's deadline: this one may
        # write less, so that it ends in time and its lines are kept.
        _next_try = _task_row.get("decode_fallback") if isinstance(_task_row, dict) else None
        if timeouts_of(_next_try):
            _max_tokens_override = token_limit(
                _max_tokens_override or settings.llm.extraction_max_tokens, _next_try
            )

        logger.info(
            "extract_chunk_started",
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            chunk_index=chunk_index,
            content_length=len(chunk_content),
        )

        # Create LLM metrics collector
        provider = settings.llm.chat_provider
        extraction_model = getattr(settings.llm, f"{provider}_extraction_model", None)
        chat_model = getattr(settings.llm, f"{provider}_chat_model", "unknown")
        metrics_collector = LLMMetricsCollector(
            source_id=source_id,
            chunk_task_id=chunk_task_id,
            database_name=database_name,
            operation_type="entity_extraction",
            provider=provider,
            model=extraction_model or chat_model,
            custom_input_cost=settings.llm.token_cost_input_per_million,
            custom_output_cost=settings.llm.token_cost_output_per_million,
        )

        try:
            # Guarded claim. rows=0 means the row went ``completed`` between
            # _check_stale_chunk_task's read above and this write — another
            # delivery of the same chunk_task_id finished in the gap. Bail
            # BEFORE the billable LLM call rather than re-extracting a chunk
            # whose output is already durable.
            if adapter.start_chunk_task_with_input(chunk_task_id, chunk_content) == 0:
                logger.info(
                    "extract_chunk_skipped_claim_refused",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                    reason="chunk_task_completed_before_claim",
                )
                return {
                    "success": False,
                    "skipped": True,
                    "reason": "task_already_completed",
                    "chunk_task_id": chunk_task_id,
                }

            # Spend-cap pre-check (2026-05-19, P0): refuse extraction
            # before the LLM call if the per-source or per-day token
            # budget is already at/over the cap. Raises permanent
            # LLMSpendCapExceededError — queue won't retry, source is
            # marked failed instead of continuing to bill.
            from chaoscypher_core.services.llm.spend import get_llm_spend_tracker

            spend_tracker = get_llm_spend_tracker()
            spend_tracker.check_and_raise(
                source_id if isinstance(source_id, str) else None,
                settings,
                adapter=adapter,
                database_name=database_name,
            )

            # Workstream 8 (2026-05-07) — apply snapshot overrides for
            # the loop-detector thresholds + examples flags so a mid-job
            # settings.yaml edit cannot drift across in-flight chunks.
            # Each key falls back to the live engine_settings value when
            # the snapshot doesn't carry it (legacy job rows).
            engine_settings = _apply_snapshot_overrides(engine_settings, _extraction_config)

            # The running list (spec 2026-10-11): what the job's completed lower
            # chunks named, read now, right before the LLM call, so as many of
            # them as have finished are in it. Never waits: a lower chunk still
            # running is not listed, and the ``known_entities`` metric says how
            # many groups the list saw (the CLI loop's list is complete; this one
            # is best-effort).
            # At limit 0 the list is off: no lower row's JSON is loaded.
            known = KnownEntities.for_plan(_chunk_kwargs, engine_settings)
            if known.enabled:

                def _build_known() -> None:
                    """Read and fold the completed lower chunks."""
                    known_entities_from_rows(
                        adapter.get_completed_chunk_entities(
                            job_id, before_chunk_index=chunk_index
                        ),
                        known=known,
                    )

                # In a thread: the work grows with every lower chunk (about 0.4 s
                # at chunk 1,000), and on the loop it held up every other slot.
                # Rebuilt each time rather than kept: next to the model call it
                # is small, and a kept list would have to follow re-runs and
                # lower chunks that finish late. Run to its end even when this
                # task is cancelled: the thread uses this handler's session,
                # which the cancel path needs next.
                _, _build_cancelled = await _run_uncancellable(asyncio.to_thread(_build_known))
                if _build_cancelled is not None:
                    raise _build_cancelled
            logger.info(
                "chunk_known_entities_built",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                **known.stats(),
            )

            extractor = AIEntityExtractor(settings=engine_settings)

            # Rate-limited stream-activity heartbeat. Touches last_activity_at
            # at most once every stream_heartbeat_min_interval_seconds while
            # the LLM stream is producing tokens. If the stream stalls (TCP
            # open but no tokens emitted) the callback simply stops firing
            # and SourceRecovery correctly classifies the source as stalled
            # after stalled_threshold_seconds — a wall-clock heartbeat would
            # mask this real failure mode.
            heartbeat_min_interval = float(
                settings.source_recovery.stream_heartbeat_min_interval_seconds
            )
            last_beat_at = 0.0

            async def _on_stream_progress() -> None:
                """Stamp ``last_activity_at`` at most once per heartbeat interval.

                Silently no-ops when ``source_id`` is not a string (recovery
                tracking is source-scoped). DB write failures are logged but
                never raised — a heartbeat hiccup must not poison the chunk.
                The UPDATE + COMMIT is offloaded like the post-commit
                checkpoint below — a write that loses the writer lock must
                not park the event loop the operations poller shares.
                """
                nonlocal last_beat_at
                if not isinstance(source_id, str):
                    return
                now = time.monotonic()
                if now - last_beat_at < heartbeat_min_interval:
                    return
                last_beat_at = now
                try:
                    await asyncio.to_thread(
                        adapter.update_source_last_activity,
                        source_id=source_id,
                        database_name=database_name,
                        at_time=datetime.now(UTC),
                    )
                except Exception as hb_exc:
                    logger.warning(
                        "stream_heartbeat_db_write_failed",
                        source_id=source_id,
                        chunk_task_id=chunk_task_id,
                        error_type=type(hb_exc).__name__,
                        error_message=str(hb_exc),
                    )

            # What this attempt drops and flags, written once its output is stored:
            # a degenerate answer climbs the ladder and must leave no counts behind.
            tally = CounterTally()
            llm_start = time.perf_counter()
            with decoding_applied(_decode_fallback):
                (
                    chunk_entities,
                    chunk_relationships,
                    input_tokens,
                    output_tokens,
                    extraction_metrics,
                ) = await extractor.extract_single_chunk(
                    chunk_content=chunk_content,
                    **_chunk_kwargs,
                    metrics_collector=metrics_collector,
                    # ``edge_type_constraints`` is not a per-chunk input: type
                    # constraints run cross-chunk after dedup in the finalizer
                    # (``apply_cross_chunk_relationship_filters``).
                    on_stream_progress=_on_stream_progress,
                    temperature_override=_temperature_override,
                    max_tokens_override=_max_tokens_override,
                    adapter=tally,
                    source_id=source_id if isinstance(source_id, str) else None,
                    database_name=database_name,
                    known=known,
                )
            extraction_metrics["known_entities"] = known.stats()
            record_decode_fallback(_decode_fallback, metrics_collector, extraction_metrics)
            llm_duration_ms = int((time.perf_counter() - llm_start) * 1000)

            # Degenerate-output guard: an empty output on a non-trivial chunk
            # (qwen3 reasoning-mode timeouts, gemini RECITATION soft-stops,
            # ollama transient stream resets: the rest of the pipeline cannot
            # tell that from "nothing to extract"), a loop abort, or output
            # none of which parsed. Raised as a retryable degenerate error so
            # the failure handler requeues on the next rung of the ladder; the
            # one check the CLI path runs too (``degenerate_output_check``).
            _degenerate = degenerate_output_check(
                output_tokens=output_tokens,
                entities=chunk_entities,
                relationships=chunk_relationships,
                chunk_metrics=extraction_metrics,
                chunk_content=chunk_content,
                engine_settings=engine_settings,
                provider=settings.llm.chat_provider,
                model=extraction_model or chat_model,
                last_attempt=_row_retries >= settings.retries.extraction_chunk_max,
                duration_ms=llm_duration_ms,
            )
            if _degenerate is not None:
                raise _degenerate
            # What the kept output still is (a last try keeps a loop abort or
            # an unparseable answer): read now, before the persist consumes
            # the metrics, for the rescued-by-fallback counter below.
            _kept_degenerate = degenerate_kind(
                output_tokens=output_tokens,
                entities=chunk_entities,
                relationships=chunk_relationships,
                chunk_metrics=extraction_metrics,
                chunk_content=chunk_content,
                engine_settings=engine_settings,
            )

            # Eager-embed raw entities BEFORE the persistence transaction so
            # the embedding HTTP call never runs while the SQLite writer lock
            # is held (2026-05-20 writer-lock-contention root fix — the same
            # principle the commit-pipeline hoist enforces). A finalize-handler
            # crash before complete_chunk_task_with_output discards the
            # pre-computed embeddings; finalize backfills next pass. Best-
            # effort throughout: factory-load OR embed failure both fall
            # through to NULL persistence. Skips the factory lookup entirely
            # on empty chunks.
            _chunk_entity_embeddings: list[list[float]] | None = None
            if chunk_entities:
                try:
                    from chaoscypher_core.repo_factories import (
                        get_embedding_service,
                    )

                    _embedding_service = get_embedding_service()
                except Exception as exc:
                    logger.warning(
                        "chunk_entity_embedding_service_unavailable",
                        error_type=type(exc).__name__,
                        error_message=str(exc),
                    )
                    _embedding_service = None
                _chunk_entity_embeddings = await _compute_chunk_entity_embeddings(
                    chunk_entities, _embedding_service
                )

            # Persist metrics, prompts, and chunk output atomically. A mid-write
            # exception rolls back all three so the chunk-retry path replays
            # from a clean slate. Audit fix #H/core (complete_chunk transaction).
            #
            # The transaction body is offloaded to a worker thread via
            # ``asyncio.to_thread`` so any ``SafeSession._retry_delay``
            # ``time.sleep`` triggered by SQLITE_BUSY contention only blocks
            # this handler's thread, not the event loop running the other
            # Operations-queue slots (2026-05-23 perf fix; matches the
            # pattern of the 2026-05-21 ``loader_registry.load_document``
            # hoist into ``asyncio.to_thread``).
            def _run_chunk_persist_txn() -> tuple[str, bool, int, int]:
                """Persist this chunk's metrics inside one write transaction.

                The trailing element is ``complete_chunk_task_with_output``'s
                rowcount: 0 means this delivery lost the completion race and
                MUST NOT bump the job counter (see the guard's contract).
                """
                with adapter.transaction():
                    persist_chunk_metrics(
                        adapter,
                        metrics_collector,
                        chunk_task_id,
                        chunk_index,
                        chunk_content,
                        chunk_entities,
                        chunk_relationships,
                    )

                    # Add chunk metadata to entities and relationships
                    for entity in chunk_entities:
                        entity["chunk_index"] = chunk_index
                    for rel in chunk_relationships:
                        rel["chunk_index"] = chunk_index

                    # F47: schema-validate before persistence. A malformed entity or
                    # relationship dict here means the parser/handler upstream emitted
                    # something off-spec — surface it now (raises DataIntegrityError,
                    # rolling the transaction back so the chunk is marked failed and
                    # the corrupt payload never lands on the row) rather than letting
                    # it land in the JSON column and fail later during finalization.
                    validate_raw_entities(
                        chunk_entities,
                        chunk_task_id=chunk_task_id,
                        stage="write",
                        logger=logger,
                    )
                    validate_raw_relationships(
                        chunk_relationships,
                        chunk_task_id=chunk_task_id,
                        stage="write",
                        logger=logger,
                    )

                    # Store shared prompts on the job (once) — must happen before
                    # stripping _prompt_data from extraction_metrics
                    _store_job_prompts(adapter, job_id, extraction_metrics)

                    # Store output + results in single atomic close. Pop the
                    # Workstream 8 observability fields so they don't linger
                    # in the metrics dict after persistence (the chunk
                    # handler increments the source-level counters below).
                    _finish_reason = extraction_metrics.pop("finish_reason", "unknown")
                    _aborted_by_loop = bool(extraction_metrics.pop("aborted_by_loop", False))
                    extraction_metrics.pop("abort_reason", None)  # logged; the probes record it
                    # Workstream 2 (2026-05-08): pop the parser-drop count so
                    # it gets incremented on the source row below alongside
                    # the other LLM-stage observability counters.
                    _parser_lines_dropped = int(
                        extraction_metrics.pop("parser_lines_dropped", 0) or 0
                    )
                    _completed_rows = adapter.complete_chunk_task_with_output(
                        task_id=chunk_task_id,
                        llm_response_json=extraction_metrics.pop("raw_llm_response", ""),
                        llm_duration_ms=llm_duration_ms,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        context_window_available=settings.llm.ai_context_window,
                        raw_entities=chunk_entities,
                        raw_entity_embeddings=_chunk_entity_embeddings,
                        raw_relationships=chunk_relationships,
                        invalid_relationship_count=extraction_metrics.get(
                            "invalid_relationship_count", 0
                        ),
                        chunk_sentences=extraction_metrics.get("sentences"),
                        filtering_log=extraction_metrics.pop("filtering_log", None),
                        finish_reason=_finish_reason,
                        aborted_by_loop=_aborted_by_loop,
                        decode_fallback=extraction_metrics.get(DECODE_FALLBACK_KEY),
                    )
                    return (
                        _finish_reason,
                        _aborted_by_loop,
                        _parser_lines_dropped,
                        _completed_rows,
                    )

            # Not cancellable from here to the counted chunk: the commit lands
            # whether or not we wait for it, and a completed row nobody counted
            # keeps the job one short of its finalize.
            (
                (
                    _chunk_finish_reason,
                    _chunk_aborted_by_loop,
                    _chunk_parser_lines_dropped,
                    _chunk_completed_rows,
                ),
                _cancellation,
            ) = await _run_uncancellable(asyncio.to_thread(_run_chunk_persist_txn))

            # Everything below runs AFTER the chunk's output is durably
            # committed. A failure here must not route to the outer except: the
            # chunk did not fail.
            # Log and return success instead; a missed progress bump or
            # activity checkpoint is reconciled by SourceRecovery. Mirrors the
            # import-commit guard ("Never let a snapshot-refresh failure undo
            # the commit success", import_service.py).
            async def _count_the_chunk() -> dict[str, Any] | None:
                """The bookkeeping of the committed row; the skip result of a lost race."""
                try:
                    # Track tokens AFTER successful SQLite commit so a rollback does not
                    # leave a phantom Valkey bump that double-counts on retry.
                    if input_tokens > 0 or output_tokens > 0:
                        from chaoscypher_core.queue import queue_client as _qc

                        await _qc.track_tokens(QUEUE_LLM, input_tokens, output_tokens)

                        # Feed the spend tracker so the per-source / per-day cap
                        # observes this chunk's consumption. Same post-commit
                        # placement as the queue counter to avoid double-counting.
                        spend_tracker.record(
                            source_id if isinstance(source_id, str) else None,
                            input_tokens + output_tokens,
                            adapter=adapter,
                            database_name=database_name,
                        )

                    # Lost the completion race: another delivery of this same
                    # chunk_task_id already wrote the terminal row, so THIS run's
                    # output was never persisted. The token spend above is still
                    # recorded — those tokens were really burned and the spend cap
                    # must see them — but everything below is per-chunk
                    # bookkeeping that the winning delivery already did. Bumping
                    # the job counter here is precisely the defect the guard
                    # exists to close: two increments for one chunk satisfy the
                    # finalize predicate (completed_chunks + failed_chunks >=
                    # total_chunks) one chunk early, and leave completed_chunks
                    # permanently wrong for the progress UI.
                    if _chunk_completed_rows == 0:
                        logger.warning(
                            "extract_chunk_completion_lost_race",
                            chunk_task_id=chunk_task_id,
                            job_id=job_id,
                            chunk_index=chunk_index,
                            reason="chunk_task_no_longer_running",
                        )
                        return {
                            "success": False,
                            "skipped": True,
                            "reason": "task_completed_by_other_delivery",
                            "chunk_task_id": chunk_task_id,
                        }

                    # Bump source-level observability counters. Done after the
                    # transaction so a rollback (which would have raised before
                    # this point) cannot double-count. Both increments are
                    # best-effort — ``increment_quality_counter`` already
                    # logs+swallows any failure.
                    if isinstance(source_id, str):
                        from chaoscypher_core.services.quality.counters import (
                            QualityCounter,
                            increment_quality_counter,
                        )
                        from chaoscypher_core.services.quality.finalization import (
                            record_counts,
                        )

                        await record_counts(
                            tally.counts,
                            adapter=adapter,
                            source_id=source_id,
                            database_name=database_name,
                        )
                        if _chunk_finish_reason == "length":
                            await increment_quality_counter(
                                adapter=adapter,
                                source_id=source_id,
                                database_name=database_name,
                                counter=QualityCounter.LLM_CHUNKS_TRUNCATED,
                                n=1,
                            )
                        if _chunk_aborted_by_loop:
                            await increment_quality_counter(
                                adapter=adapter,
                                source_id=source_id,
                                database_name=database_name,
                                counter=QualityCounter.LLM_CHUNKS_ABORTED_BY_LOOP,
                                n=1,
                            )
                        if _chunk_parser_lines_dropped > 0:
                            await increment_quality_counter(
                                adapter=adapter,
                                source_id=source_id,
                                database_name=database_name,
                                counter=QualityCounter.PARSER_LINES_DROPPED,
                                n=_chunk_parser_lines_dropped,
                            )
                        # Zero yield and a rescue on the ladder: the rule the CLI
                        # path shares (``chunk_failures.completion_counters``).
                        for _completion_counter in completion_counters(
                            output_tokens=output_tokens,
                            entities=chunk_entities,
                            relationships=chunk_relationships,
                            chunk_metrics=extraction_metrics,
                            degenerate=_kept_degenerate,
                        ):
                            await increment_quality_counter(
                                adapter=adapter,
                                source_id=source_id,
                                database_name=database_name,
                                counter=_completion_counter,
                                n=1,
                            )

                    # Update progress and maybe trigger finalization
                    await self._update_chunk_progress(
                        adapter=adapter,
                        job_id=job_id,
                        source_id=source_id,
                        database_name=database_name,
                        chunk_task_id=chunk_task_id,
                        chunk_index=chunk_index,
                        task_outcome="completed",
                        settings=settings,
                    )

                    # Checkpoint last_activity_at so the source-reconciler can
                    # distinguish real progress from a stall. This runs on the
                    # per-chunk hot path so the checkpoint is fine-grained.
                    # Guard source_id like every other source-scoped call in this
                    # handler (heartbeat / spend tracker / progress) — job.get(
                    # "source_id") may be None, and an UPDATE against a null id is a
                    # silent no-op at best.
                    if isinstance(source_id, str):
                        # Offloaded like the sibling writes in
                        # ``_update_chunk_progress`` — an UPDATE + COMMIT that
                        # loses the writer lock must not park the event loop.
                        await asyncio.to_thread(
                            adapter.update_source_last_activity,
                            source_id=source_id,
                            database_name=database_name,
                            at_time=datetime.now(UTC),
                        )
                except Exception:
                    logger.exception(
                        "chunk_post_commit_tail_failed",
                        chunk_task_id=chunk_task_id,
                        job_id=job_id,
                        chunk_index=chunk_index,
                    )
                return None

            lost_race, _cancellation = await _run_uncancellable(
                _count_the_chunk(), cancellation=_cancellation
            )
            if _cancellation is not None:
                # The chunk is stored and counted, so there is nothing to requeue.
                logger.info(
                    "extract_chunk_cancelled_after_completion",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                )
            if lost_race is not None:
                return lost_race

            return {
                "success": True,
                "chunk_task_id": chunk_task_id,
                "entity_count": len(chunk_entities),
                "relationship_count": len(chunk_relationships),
            }

        except asyncio.CancelledError:
            return await self._handle_chunk_cancellation(
                adapter,
                data,
                chunk_task_id,
                job_id,
                database_name,
                chunk_index,
                settings,
                source_id=source_id,
                expected_retries=_delivery_token,
                timed_out=ran_to_deadline(
                    QUEUE_LLM,
                    time.monotonic() - handler_started,
                    default=settings.timeouts.llm_worker_default,
                ),
            )

        except Exception as exc:
            return await self._handle_chunk_failure(
                adapter,
                exc,
                chunk_task_id,
                job_id,
                database_name,
                chunk_index,
                settings,
                data=data,
                source_id=source_id,
                expected_retries=_delivery_token,
            )

    async def _finalize_extraction_handler(
        self,
        data: dict[str, Any],
        metadata: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Delegate to the extraction finalizer module.

        Args:
            data: Task data with job ID and configuration.
            metadata: Task metadata.
            task_id: Queue task ID.

        Returns:
            Result dictionary with final extraction statistics.

        """
        return await finalize_extraction_handler(
            graph_repository=self.graph_repository,
            llm_service=self.llm_service,
            source_repository=self.source_repository,
            chunk_extraction_service=self,
            data=data,
            metadata=metadata,
            task_id=task_id,
        )

    # ------------------------------------------------------------------
    # _extract_chunk_handler helpers
    # ------------------------------------------------------------------

    async def _update_chunk_progress(
        self,
        *,
        adapter: SqliteAdapter,
        job_id: str,
        source_id: str,
        database_name: str,
        chunk_task_id: str,
        chunk_index: int,
        task_outcome: str,
        settings: Settings,
    ) -> None:
        """Atomically bump the chunk counter and auto-enqueue finalize.

        Uses ``adapter.increment_job_completed_and_check`` — a
        transactional UPDATE-then-read — so two concurrent chunk
        handlers can't both observe the terminal transition. The
        single transaction that observes ``is_terminal=True`` is the
        one that enqueues OP_FINALIZE_EXTRACTION.

        Args:
            adapter: Storage adapter.
            job_id: Extraction job ID.
            source_id: Source under extraction (needed for step progress
                and finalize enqueue metadata).
            database_name: Database context.
            chunk_task_id: Chunk task ID for logging.
            chunk_index: Chunk index for logging.
            task_outcome: Either ``"completed"`` or ``"failed"``.
            settings: Application settings.
        """
        # Offloaded to a worker thread for the same reason the chunk-persist
        # transaction 150 lines above is (see the rationale comment there):
        # ``increment_job_completed_and_check`` and ``update_step_progress``
        # are plain ``def`` writer-lock work, so a COMMIT that loses the lock
        # would park the whole event loop inside SQLite's busy handler and
        # then add ``SafeSession._retry_delay``'s ``time.sleep`` on top —
        # stalling every other Operations-queue slot and the heartbeat
        # refresher that keeps live tasks from being judged abandoned.
        #
        # Shielded because ``asyncio.to_thread`` cannot cancel the thread it
        # started: a cancel delivered while we await it (the worker's
        # ``asyncio.wait_for`` timeout, or the shutdown drain's
        # ``task.cancel()``) abandons ``progress`` while the thread's COMMIT
        # still lands. ``is_terminal`` is not a report but the atomic *claim*
        # of the finalize transition (``finalize_claimed = 0 -> 1``), so
        # dropping it burns the claim for good — no other handler, not even a
        # re-delivery of this chunk, can observe it again, and the job's
        # auto-finalize waits for ``services/sources/recovery.py``. So keep
        # waiting for the result we already paid for, remember the
        # cancellation, act on the progress, and re-raise at the end.  If the
        # increment itself raised, ``result()`` re-raises that instead and the
        # cancellation is dropped: nothing committed, so there is no claim to
        # protect, and the caller's post-commit tail guard handles the failure
        # exactly as it does with no cancel in flight.
        progress, cancellation = await _run_uncancellable(
            asyncio.to_thread(
                adapter.increment_job_completed_and_check,
                job_id=job_id,
                database_name=database_name,
                outcome=task_outcome,
            )
        )

        # counted = completed + failed so the UI bar keeps advancing even
        # when chunks fail.
        counted = progress["completed"] + progress["failed"]
        total = progress["total"]

        logger.info(
            "chunk_progress_updated",
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            chunk_index=chunk_index,
            outcome=task_outcome,
            completed=progress["completed"],
            failed=progress["failed"],
            total=total,
            is_terminal=progress["is_terminal"],
            cancelled_mid_increment=cancellation is not None,
        )

        if progress["is_terminal"]:

            async def _spend_the_claim() -> None:
                """Read the job's flags and enqueue the finalize it claimed."""
                job = await asyncio.to_thread(adapter.get_extraction_job, job_id)
                generate_embeddings = bool(job.get("generate_embeddings", True)) if job else True
                await self.queue_finalize_extraction(
                    job_id=job_id,
                    source_id=source_id,
                    database_name=database_name,
                    generate_embeddings=generate_embeddings,
                    priority=settings.priorities.background,
                )

            # Unbreakable for the same reason the increment above is, and it
            # is the half that matters: the claim is already spent in the DB
            # the moment that increment commits, so this tail is the only
            # thing that can turn it into a queued finalize.
            #
            # It runs FIRST, before the step-progress write below, precisely
            # so no unshielded await sits between the claim and the enqueue —
            # the enqueue does not depend on that write, and any await in
            # between is one more place a cancel lands and loses the
            # finalize, which is how this hole kept moving one await later.
            _, cancellation = await _run_uncancellable(
                _spend_the_claim(), cancellation=cancellation
            )
            logger.info(
                "auto_finalize_triggered",
                job_id=job_id,
                source_id=source_id,
                total_chunks=total,
                completed_chunks=progress["completed"],
                failed_chunks=progress["failed"],
            )

        # Update step progress for the UI. Deliberately the LAST thing and
        # deliberately unprotected — it is the one await in this method a
        # cancel may still take out, in either of two ways: skipped outright
        # when a cancellation was already absorbed above, or cancelled
        # mid-hop when this is the first cancel to arrive (it then raises
        # straight out of this method). Both are fine now that it runs after
        # the enqueue: it is a cosmetic bar update that the next chunk or
        # finalization rewrites, and not worth holding a cancelled worker in
        # another writer-lock thread hop. One wrinkle it does leave: on the
        # terminal chunk the finalize is already enqueued above, so a slow
        # hop here can land after the finalizer wrote its own "Finalizing…"
        # label and briefly overwrite it. Cosmetic only — nothing gates on
        # the step fields, and the finalizer's next write restores it.
        if source_id and cancellation is None:
            await asyncio.to_thread(
                adapter.update_step_progress,
                source_id,
                counted,
                total,
                f"Analyzing chunk {counted}/{total}",
            )

        if cancellation is not None:
            # Everything the claim had to buy is now durable: the counter
            # committed and, for a terminal chunk, the finalize is queued.
            # ``_extract_chunk_handler`` runs this shielded, so a cancel
            # reaches here only from a caller that did not.
            raise cancellation

    async def _handle_chunk_cancellation(
        self,
        adapter: SqliteAdapter,
        data: dict[str, Any],
        chunk_task_id: str,
        job_id: str,
        database_name: str,
        chunk_index: int,
        settings: Settings,
        source_id: str | None = None,
        expected_retries: int | None = None,
        timed_out: bool = False,
    ) -> dict[str, Any]:
        """Handle CancelledError for chunk extraction (retry or fail permanently).

        Args:
            adapter: Storage adapter.
            data: Original task data (for re-queuing).
            chunk_task_id: Chunk task ID.
            job_id: Extraction job ID.
            database_name: Database context.
            chunk_index: Chunk index.
            settings: Application settings.
            source_id: Source under extraction, forwarded to the requeue's
                ``queue_extract_chunk`` call so the fresh task's metadata
                keeps satisfying ``QueueClient.in_flight_chunk_task_ids``.
                Optional (default ``None``) only so direct unit tests of
                this method don't all need updating; the real caller
                (``_extract_chunk_handler``) always supplies it.
            expected_retries: The row's ``retry_count`` when this delivery
                started (the delivery token, :func:`_superseded_delivery`);
                None checks nothing.
            timed_out: The worker's deadline ended the try, not a shutdown:
                the next try gets a smaller output-token limit
                (``chunk_failures.token_limit``), and one such try is granted
                even when the retries are spent, or the chunk would be lost.

        Returns:
            Result dictionary.
        """
        current_task = adapter.get_chunk_task(chunk_task_id)
        superseded = _superseded_delivery(
            current_task,
            expected_retries,
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            chunk_index=chunk_index,
            outcome="cancellation",
        )
        if superseded is not None:
            return superseded
        current_retries = current_task.get("retry_count", 0) if current_task else 0

        next_try = current_task.get("decode_fallback") if current_task else None
        shorter_try_left = timed_out and timeouts_of(next_try) < MAX_TIMEOUTS
        if current_retries < settings.retries.extraction_chunk_max or shorter_try_left:
            logger.warning(
                "extract_chunk_cancelled_requeuing",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                retry_count=current_retries + 1,
                max_retries=settings.retries.extraction_chunk_max,
                reason="worker_timeout_or_cancellation",
            )

            try:
                requeued_rows = adapter.requeue_chunk_task(
                    chunk_task_id,
                    attempt=current_retries,
                    error_message=f"Retry {current_retries + 1}: timeout/cancellation",
                    updates=(
                        {"decode_fallback": next_try_record(next_try, timed_out=True)}
                        if timed_out
                        else None
                    ),
                )
            except Exception as fail_exc:
                logger.warning(
                    "update_chunk_task_failed",
                    event_key="update_chunk_task_failed",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                    original_exception_type="asyncio.CancelledError",
                    original_exception_message=f"Retry {current_retries + 1}: timeout/cancellation",
                    fail_exception_type=type(fail_exc).__name__,
                    fail_exception_message=str(fail_exc),
                )
                raise
            if requeued_rows == 0:
                return _handled_by_other_delivery(chunk_task_id)
            try:
                new_queue_task_id = await self.queue_extract_chunk(
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    source_id=source_id,
                    database_name=database_name,
                    chunk_index=chunk_index,
                    hierarchical_group_id=data.get("hierarchical_group_id"),
                    small_chunk_ids=data.get("small_chunk_ids"),
                    priority=settings.priorities.background,
                )
                _repoint_chunk_task_queue_id(adapter, chunk_task_id, new_queue_task_id)
            except asyncio.CancelledError:
                # Graceful worker shutdown: the requeue call was itself
                # cancelled before it could enqueue.  Log the moment so
                # it's queryable, then re-raise — returning normally here
                # would leave the chunk in a half-cancelled / unrequeued
                # state with the worker thinking the task completed.
                logger.warning(
                    "chunk_requeue_cancelled_during_shutdown",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                    retry_count=current_retries + 1,
                    database_name=database_name,
                )
                raise
            except Exception:
                # Workstream 8 (2026-05-07) — surface re-enqueue failures.
                # The DB has already been flipped to ``status='queued'``
                # so SourceRecovery will re-dispatch this chunk on its
                # 60s loop; logging the moment of failure makes the
                # silent miss queryable.
                logger.warning(
                    "chunk_requeue_enqueue_failed",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                    retry_count=current_retries + 1,
                    exc_info=True,
                )

            return {
                "success": False,
                "chunk_task_id": chunk_task_id,
                "error": "Task cancelled, requeued for retry",
                "retry_count": current_retries + 1,
            }

        # Max retries exceeded
        logger.warning(
            "extract_chunk_cancelled_max_retries",
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            chunk_index=chunk_index,
            retry_count=current_retries,
            max_retries=settings.retries.extraction_chunk_max,
            reason="max_retries_exceeded",
        )

        try:
            failed_rows = adapter.fail_chunk_task(
                task_id=chunk_task_id,
                error_message=f"Task cancelled after {current_retries + 1} attempts (timeout)",
                error_type="CancelledError",
                attempt=current_retries,
            )
        except Exception as fail_exc:
            logger.warning(
                "fail_handler_raised",
                event_key="fail_handler_raised",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                original_exception_type="asyncio.CancelledError",
                original_exception_message=f"Task cancelled after {current_retries + 1} attempts (timeout)",
                fail_exception_type=type(fail_exc).__name__,
                fail_exception_message=str(fail_exc),
            )
            raise
        if failed_rows == 0:
            return _handled_by_other_delivery(chunk_task_id)
        # Route through the shared counter + auto-finalize helper so
        # a terminal-on-failure job still gets its finalization
        # transaction. source_id is looked up from the job record.
        with suppress(Exception):
            job = adapter.get_extraction_job(job_id)
            source_id = job.get("source_id") if job else None
            if source_id:
                from chaoscypher_core.services.quality.counters import (
                    QualityCounter,
                    increment_quality_counter,
                )

                await increment_quality_counter(
                    adapter=adapter,
                    source_id=source_id,
                    database_name=database_name,
                    counter=QualityCounter.LLM_CHUNKS_TIMED_OUT,
                )
                await self._update_chunk_progress(
                    adapter=adapter,
                    job_id=job_id,
                    source_id=source_id,
                    database_name=database_name,
                    chunk_task_id=chunk_task_id,
                    chunk_index=chunk_index,
                    task_outcome="failed",
                    settings=settings,
                )

        return {
            "success": False,
            "chunk_task_id": chunk_task_id,
            "error": f"Task cancelled after {current_retries + 1} attempts",
            "max_retries_exceeded": True,
        }

    # Suppression rationale: each guarded write that another delivery beat
    # returns the skip result at once.
    async def _handle_chunk_failure(  # noqa: PLR0911
        self,
        adapter: SqliteAdapter,
        exc: Exception,
        chunk_task_id: str,
        job_id: str,
        database_name: str,
        chunk_index: int,
        settings: Settings,
        data: dict[str, Any] | None = None,
        source_id: str | None = None,
        expected_retries: int | None = None,
    ) -> dict[str, Any]:
        """Handle general exception during chunk extraction.

        Args:
            adapter: Storage adapter.
            exc: The exception that occurred.
            chunk_task_id: Chunk task ID.
            job_id: Extraction job ID.
            database_name: Database context.
            chunk_index: Chunk index.
            settings: Application settings.
            data: Original handler data dict; used to forward
                ``hierarchical_group_id`` and ``small_chunk_ids`` when
                requeuing a retryable failure.
            source_id: Source under extraction, forwarded to the requeue's
                ``queue_extract_chunk`` call so the fresh task's metadata
                keeps satisfying ``QueueClient.in_flight_chunk_task_ids``.
                Optional (default ``None``) only so direct unit tests of
                this method don't all need updating; the real caller
                (``_extract_chunk_handler``) always supplies it.
            expected_retries: The row's ``retry_count`` when this delivery
                started (the delivery token, :func:`_superseded_delivery`):
                when another delivery already handled this attempt, nothing
                is written and nothing requeued. None checks nothing.

        Returns:
            Result dictionary.
        """
        from chaoscypher_core.exceptions import LLMModelError, ModelCapabilityError

        # Read once: the writes below are guarded by the attempt checked here.
        current_task = adapter.get_chunk_task(chunk_task_id)
        if expected_retries is not None:
            superseded = _superseded_delivery(
                current_task,
                expected_retries,
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                outcome="failure",
            )
            if superseded is not None:
                return superseded

        error_message = str(exc)
        is_fatal_error = isinstance(exc, (ModelCapabilityError, LLMModelError))

        if is_fatal_error:
            logger.exception(
                "extract_chunk_fatal_llm_error",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                error_type=type(exc).__name__,
                error_message=error_message,
                model=getattr(exc, "model", None),
                capability=getattr(exc, "capability", None),
            )
        else:
            logger.exception(
                "extract_chunk_failed",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                error_type=type(exc).__name__,
                error_message=error_message,
            )

        # Retryable LLM transients (rate limit, transient service error)
        # mirror the cancellation-retry contract: requeue up to
        # settings.retries.extraction_chunk_max before failing
        # permanently. Fatal LLM errors and generic exceptions keep
        # the original fail-once behavior.
        is_retryable = is_retryable_chunk_failure(exc)
        current_retries = current_task.get("retry_count", 0) if current_task else 0
        if is_retryable:
            if current_retries < settings.retries.extraction_chunk_max:
                logger.warning(
                    "extract_chunk_retryable_error_requeuing",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                    retry_count=current_retries + 1,
                    max_retries=settings.retries.extraction_chunk_max,
                    error_type=type(exc).__name__,
                    error_message=error_message,
                )
                try:
                    requeued_rows = adapter.requeue_chunk_task(
                        chunk_task_id,
                        attempt=current_retries,
                        error_message=(
                            f"Retry {current_retries + 1}: {type(exc).__name__}: {error_message}"
                        ),
                        # the rung the next delivery asks at (it computes the decoding
                        # from its own settings): up on degenerate output only
                        updates={
                            "decode_fallback": next_try_record(
                                current_task.get("decode_fallback") if current_task else None,
                                failure=exc,
                            )
                        },
                    )
                except Exception as fail_exc:
                    logger.warning(
                        "update_chunk_task_failed",
                        event_key="update_chunk_task_failed",
                        chunk_task_id=chunk_task_id,
                        job_id=job_id,
                        chunk_index=chunk_index,
                        original_exception_type=type(exc).__name__,
                        original_exception_message=error_message,
                        fail_exception_type=type(fail_exc).__name__,
                        fail_exception_message=str(fail_exc),
                    )
                    raise
                if requeued_rows == 0:
                    return _handled_by_other_delivery(chunk_task_id)
                _data = data or {}
                try:
                    new_queue_task_id = await self.queue_extract_chunk(
                        chunk_task_id=chunk_task_id,
                        job_id=job_id,
                        source_id=source_id,
                        database_name=database_name,
                        chunk_index=chunk_index,
                        hierarchical_group_id=_data.get("hierarchical_group_id"),
                        small_chunk_ids=_data.get("small_chunk_ids"),
                        priority=settings.priorities.background,
                        delay_seconds=provider_wait_seconds(exc),
                    )
                    _repoint_chunk_task_queue_id(adapter, chunk_task_id, new_queue_task_id)
                except Exception:
                    # Workstream 8 (2026-05-07) — surface re-enqueue
                    # failures on the retryable-error path. SourceRecovery
                    # picks up orphaned chunks on its 60s loop; we just
                    # stop pretending the moment of failure didn't happen.
                    logger.warning(
                        "chunk_retry_requeue_failed",
                        chunk_task_id=chunk_task_id,
                        job_id=job_id,
                        chunk_index=chunk_index,
                        retry_count=current_retries + 1,
                        original_error_type=type(exc).__name__,
                        exc_info=True,
                    )
                return {
                    "success": False,
                    "chunk_task_id": chunk_task_id,
                    "error": f"Retryable error, requeued: {error_message}",
                    "retry_count": current_retries + 1,
                }
            logger.warning(
                "extract_chunk_retryable_max_retries",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                retry_count=current_retries,
                max_retries=settings.retries.extraction_chunk_max,
                error_type=type(exc).__name__,
            )
            # fall through to the existing fail_chunk_task path; mark
            # max_retries_exceeded in the return dict for observability
            try:
                failed_rows = adapter.fail_chunk_task(
                    task_id=chunk_task_id,
                    error_message=(
                        f"{type(exc).__name__} after {current_retries + 1} attempts: "
                        f"{error_message}"
                    ),
                    error_type=type(exc).__name__,
                    attempt=current_retries,
                )
            except Exception as fail_exc:
                logger.warning(
                    "fail_handler_raised",
                    event_key="fail_handler_raised",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                    original_exception_type=type(exc).__name__,
                    original_exception_message=error_message,
                    fail_exception_type=type(fail_exc).__name__,
                    fail_exception_message=str(fail_exc),
                )
                raise
            if failed_rows == 0:
                return _handled_by_other_delivery(chunk_task_id)
            with suppress(Exception):
                job = adapter.get_extraction_job(job_id)
                source_id = job.get("source_id") if job else None
                if source_id:
                    from chaoscypher_core.services.quality.counters import (
                        QualityCounter,
                        increment_quality_counter,
                    )

                    await increment_quality_counter(
                        adapter=adapter,
                        source_id=source_id,
                        database_name=database_name,
                        counter=QualityCounter.LLM_CHUNKS_FAILED_PERMANENT,
                    )
                    await self._update_chunk_progress(
                        adapter=adapter,
                        job_id=job_id,
                        source_id=source_id,
                        database_name=database_name,
                        chunk_task_id=chunk_task_id,
                        chunk_index=chunk_index,
                        task_outcome="failed",
                        settings=settings,
                    )
            return {
                "success": False,
                "chunk_task_id": chunk_task_id,
                "error": f"{type(exc).__name__} after max retries: {error_message}",
                "max_retries_exceeded": True,
            }

        try:
            failed_rows = adapter.fail_chunk_task(
                task_id=chunk_task_id,
                error_message=error_message,
                error_type=type(exc).__name__,
                attempt=current_retries,
            )
        except Exception as fail_exc:
            logger.warning(
                "fail_handler_raised",
                event_key="fail_handler_raised",
                chunk_task_id=chunk_task_id,
                job_id=job_id,
                chunk_index=chunk_index,
                original_exception_type=type(exc).__name__,
                original_exception_message=error_message,
                fail_exception_type=type(fail_exc).__name__,
                fail_exception_message=str(fail_exc),
            )
            raise
        if failed_rows == 0:
            return _handled_by_other_delivery(chunk_task_id)

        if is_fatal_error:
            try:
                settled_here = adapter.fail_extraction_job(job_id, error_message)
            except Exception as fail_exc:
                logger.warning(
                    "fail_handler_raised",
                    event_key="fail_handler_raised",
                    chunk_task_id=chunk_task_id,
                    job_id=job_id,
                    chunk_index=chunk_index,
                    original_exception_type=type(exc).__name__,
                    original_exception_message=error_message,
                    fail_exception_type=type(fail_exc).__name__,
                    fail_exception_message=str(fail_exc),
                )
                raise
            # A job the user cancelled, or another chunk failed, while this one
            # was at the model: whoever settled it set the source's status and
            # gave its slot away. The chunk failed; the source did not.
            job = adapter.get_extraction_job(job_id) if settled_here else None
            if job:
                try:
                    adapter.fail_extraction(job["source_id"], f"Extraction failed: {error_message}")
                except Exception as fail_exc:
                    logger.warning(
                        "fail_handler_raised",
                        event_key="fail_handler_raised",
                        chunk_task_id=chunk_task_id,
                        job_id=job_id,
                        source_id=job["source_id"],
                        chunk_index=chunk_index,
                        original_exception_type=type(exc).__name__,
                        original_exception_message=error_message,
                        fail_exception_type=type(fail_exc).__name__,
                        fail_exception_message=str(fail_exc),
                    )
                    raise

                # Slot-lifetime invariant (Audit fix F41): ``fail_extraction``
                # above set status=ERROR, which frees the single extraction
                # slot, so this path must dispatch the next waiting source.
                # A waiter parked by ``mark_extraction_waiting`` has no queue
                # task at all — only a row breadcrumb that
                # ``trigger_next_waiting_extraction`` reads — so without this
                # call one fatal chunk error stalls the extraction queue with
                # no recovery path. Mirrors import_service's failure-release.
                #
                # Suppressed and logged rather than raised: dispatch failure
                # must not mask the original extraction error.
                try:
                    await trigger_next_waiting_extraction(adapter, database_name, settings)
                except Exception as dispatch_exc:
                    logger.warning(
                        "trigger_next_waiting_extraction_failed",
                        source_id=job["source_id"],
                        job_id=job_id,
                        original_exception_type=type(exc).__name__,
                        original_exception_message=error_message,
                        error_type=type(dispatch_exc).__name__,
                        error_message=str(dispatch_exc),
                    )
        else:
            # Route through the shared counter + auto-finalize helper
            # so a terminal-on-failure job still gets its finalization
            # transaction. source_id is looked up from the job record.
            with suppress(Exception):
                job = adapter.get_extraction_job(job_id)
                source_id = job.get("source_id") if job else None
                if source_id:
                    from chaoscypher_core.services.quality.counters import (
                        QualityCounter,
                        increment_quality_counter,
                    )

                    await increment_quality_counter(
                        adapter=adapter,
                        source_id=source_id,
                        database_name=database_name,
                        counter=QualityCounter.LLM_CHUNKS_FAILED_PERMANENT,
                    )
                    await self._update_chunk_progress(
                        adapter=adapter,
                        job_id=job_id,
                        source_id=source_id,
                        database_name=database_name,
                        chunk_task_id=chunk_task_id,
                        chunk_index=chunk_index,
                        task_outcome="failed",
                        settings=settings,
                    )

        return {
            "success": False,
            "chunk_task_id": chunk_task_id,
            "error": error_message,
            "is_capability_error": is_fatal_error,
        }


# ------------------------------------------------------------------
# Module-level helpers (stateless, used by _extract_chunk_handler)
# ------------------------------------------------------------------


async def _compute_chunk_entity_embeddings(
    entities: list[dict[str, Any]],
    embedding_service: Any,
) -> list[list[float]] | None:
    """Embed chunk entities for cached-reuse during finalize.

    Persisted alongside ``raw_entities`` on the chunk task row so a
    finalize-handler crash doesn't trigger re-embedding the aggregated
    entity set on retry.

    Returns ``None`` when the embedding service is unavailable, the
    entity list is empty, or the call raises — callers store ``None``
    in that case and the finalize-time backfill picks it up. An entity whose
    text is longer than the model may read gets ``[]``.
    """
    if not embedding_service or not entities:
        return None
    from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
        entity_to_embedding_text,
    )

    texts = [entity_to_embedding_text(e) for e in entities]
    try:
        embeddings, _too_long = await embed_readable(embedding_service, texts)
        return list(embeddings)
    except Exception as exc:
        logger.warning(
            "chunk_entity_embedding_failed",
            entity_count=len(entities),
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        return None


def _repoint_chunk_task_queue_id(
    adapter: SqliteAdapter,
    chunk_task_id: str,
    new_queue_task_id: str,
) -> None:
    """Point the chunk row at the queue task an in-handler retry just enqueued.

    Without this the row keeps the PREVIOUS (now completed) delivery's
    ``queue_task_id``/``queued_at``, so neuron extraction recovery and
    rehydrate judge liveness against the wrong task. Only the pointer
    columns are written — not ``status`` — so a retry delivery that has
    already claimed the row (``running``) is not flipped back to
    ``queued``. Best-effort: the new task is already live, so a failed
    write is logged rather than raised.
    """
    try:
        adapter.update_chunk_task(
            chunk_task_id,
            {"queue_task_id": new_queue_task_id, "queued_at": datetime.now(UTC)},
        )
    except Exception as exc:
        logger.warning(
            "chunk_retry_queue_task_id_update_failed",
            chunk_task_id=chunk_task_id,
            queue_task_id=new_queue_task_id,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )


def _job_content_matchers(
    adapter: Any,
    job: dict[str, Any],
    database_name: str,
    engine_settings: Any,
) -> list[Any]:
    """Resolve the content-exclusion matchers the job's groups were built with.

    The group planner strips chunks with the stack pinned on the job (the
    floor plus its packs) under the source row's
    ``content_filtering`` toggle; the chunk handler re-fetches raw rows, so it
    must strip them the same way. Best-effort: a lookup failure logs and
    returns no matchers rather than failing the chunk.

    Args:
        adapter: Source repository adapter (``get_source``).
        job: The extraction job row.
        database_name: Active database.
        engine_settings: Engine settings for the domain registry.

    Returns:
        Compiled matchers, or an empty list.
    """
    # The job's stack (the floor plus its packs): the group planner strips
    # with the stack the job was created with, so the chunk handler must read
    # the same one (every member's exclusions).
    from chaoscypher_core.services.sources.engine.extraction.domains.packs import (
        job_packs,
        packs_label,
    )

    if not (job.get("forced_domain") or job.get("detected_domain") or job.get("detected_packs")):
        return []
    packs = job_packs(job)
    domain_name = packs_label(packs)
    try:
        from chaoscypher_core.operations.importing.import_service import (
            resolve_source_content_matchers,
        )
        from chaoscypher_core.services.sources.engine.extraction.domain_resolver import (
            stored_stack,
        )

        domain = stored_stack(packs, engine_settings, database_name=database_name)
        source_id = job.get("source_id")
        source_row = (
            adapter.get_source(source_id, database_name) if isinstance(source_id, str) else None
        )
        return resolve_source_content_matchers(
            domain=domain,
            file_info=None,
            source_row=source_row if isinstance(source_row, dict) else None,
        )
    except Exception as exc:
        logger.warning(
            "extract_chunk_content_matchers_unavailable",
            job_id=job.get("id"),
            domain=domain_name,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        return []


def _superseded_delivery(
    current_task: dict[str, Any] | None,
    expected_retries: int | None,
    *,
    chunk_task_id: str,
    job_id: str,
    chunk_index: int,
    outcome: str,
) -> dict[str, Any] | None:
    """The skip result when another delivery of this chunk task already handled this attempt.

    The delivery token: a delivery remembers the ``retry_count`` its row had
    when it started (``expected_retries``); its failure or cancellation
    handler re-reads the row and, when the count moved on (another delivery
    of the same attempt already requeued it, failed it or a recovery
    requeued it) or the row is completed, does nothing: no requeue, no
    retry-count bump, no failed row. Until audit wave 7 two concurrent
    deliveries at rung 0 that both failed each read the row and wrote the
    next rung, so the second wrote rung 2 and the chunk was queued twice.

    The read here and the handler's write are two statements, so two workers
    can both pass it. The writes (``requeue_chunk_task``, ``fail_chunk_task``)
    repeat the condition in their UPDATE and report 0 rows to the loser.

    Args:
        current_task: The row as read now.
        expected_retries: The row's ``retry_count`` when this delivery
            started; None checks nothing (direct callers of the handlers).
        chunk_task_id: Chunk task ID, for the log.
        job_id: Extraction job ID, for the log.
        chunk_index: Chunk index, for the log.
        outcome: What this delivery was about to record (``failure`` or
            ``cancellation``), for the log.

    Returns:
        The skip result, or None when this delivery still owns the attempt.
    """
    if expected_retries is None or not isinstance(current_task, dict):
        return None
    current = current_task.get("retry_count", 0)
    if current == expected_retries and current_task.get("status") != "completed":
        return None
    logger.info(
        "extract_chunk_delivery_superseded",
        chunk_task_id=chunk_task_id,
        job_id=job_id,
        chunk_index=chunk_index,
        outcome=outcome,
        expected_retry_count=expected_retries,
        retry_count=current,
        status=current_task.get("status"),
    )
    return _handled_by_other_delivery(chunk_task_id)


def _handled_by_other_delivery(chunk_task_id: str) -> dict[str, Any]:
    """The result of a delivery that wrote nothing: another one handled this attempt."""
    return {
        "success": False,
        "skipped": True,
        "reason": "attempt_handled_by_other_delivery",
        "chunk_task_id": chunk_task_id,
    }


def _check_stale_chunk_task(
    adapter: SqliteAdapter,
    chunk_task_id: str,
    job_id: str,
    chunk_index: int,
) -> dict[str, Any] | None:
    """Check if chunk task is stale/orphaned and should be skipped.

    Args:
        adapter: Storage adapter.
        chunk_task_id: Chunk task ID.
        job_id: Parent extraction job ID.
        chunk_index: Chunk index for logging.

    Returns:
        Skip result dict if stale, or ``None`` to proceed.
    """
    job = adapter.get_extraction_job(job_id)
    if not job:
        logger.debug(
            "extract_chunk_skipped_job_not_found",
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            chunk_index=chunk_index,
            reason="job_record_missing",
        )
        return {
            "success": False,
            "skipped": True,
            "reason": "job_not_found",
            "chunk_task_id": chunk_task_id,
        }

    if job.get("status") in ("completed", "failed", "cancelled"):
        logger.info(
            "extract_chunk_skipped_job_finished",
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            job_status=job.get("status"),
            chunk_index=chunk_index,
            reason="job_already_finalized",
        )
        return {
            "success": False,
            "skipped": True,
            "reason": "job_already_finished",
            "chunk_task_id": chunk_task_id,
        }

    chunk_task = adapter.get_chunk_task(chunk_task_id)
    if not chunk_task:
        logger.warning(
            "extract_chunk_skipped_task_not_found",
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            chunk_index=chunk_index,
            reason="chunk_task_record_missing",
        )
        return {
            "success": False,
            "skipped": True,
            "reason": "task_not_found",
            "chunk_task_id": chunk_task_id,
        }

    if chunk_task.get("status") == "completed":
        # INFO rather than WARNING: a re-dispatched chunk whose DB row
        # is already in a terminal state is expected (both the queue
        # reconciler and the source reconciler can trigger this path),
        # not an anomaly.
        logger.info(
            "extract_chunk_skipped_already_completed",
            chunk_task_id=chunk_task_id,
            job_id=job_id,
            chunk_index=chunk_index,
            reason="chunk_task_already_completed",
        )
        return {
            "success": False,
            "skipped": True,
            "reason": "task_already_completed",
            "chunk_task_id": chunk_task_id,
        }

    return None


def _store_job_prompts(
    adapter: SqliteAdapter, job_id: str, extraction_metrics: dict[str, Any]
) -> None:
    """Store shared prompt templates on the job record (once).

    Reads from ``_prompt_data`` sub-dict (set by ``extract_single_chunk``) and
    pops it from the metrics dict to free memory.

    Args:
        adapter: Storage adapter.
        job_id: Extraction job ID.
        extraction_metrics: Extraction metrics containing ``_prompt_data``.
    """
    prompt_data = extraction_metrics.pop("_prompt_data", None) or {}
    job_record = adapter.get_extraction_job(job_id)
    if not job_record:
        return
    if not job_record.get("system_prompt"):
        adapter.update_extraction_job(
            job_id,
            {
                "system_prompt": prompt_data.get("system_prompt"),
                "user_instructions": prompt_data.get("user_instructions"),
                "relationship_instructions": prompt_data.get("relationship_instructions"),
                "extraction_rules_template": prompt_data.get("extraction_rules_template"),
                "entity_templates": prompt_data.get("entity_templates"),
                "relationship_templates": prompt_data.get("relationship_templates"),
                "domain_guidance": prompt_data.get("domain_guidance"),
                "domain_examples": prompt_data.get("domain_examples"),
            },
        )
