# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared queue submission utilities for import operations.

Provides common queue submission functions used by both the API-layer
OperationsService and the worker-layer ImportOperationsService. This
eliminates duplication and ensures parameter parity across layers.

**Metadata convention:** every enqueue helper requires an explicit
``database_name`` and sets it on the task metadata. Downstream
``cancel_by_metadata`` / ``task_exists_for_source`` use this to scope
cancel and reconciliation queries per database. Callers may supply
additional keys via ``extra_metadata`` (``user_id``, ``chat_id``,
``source_id``, etc.) — the helper merges those on top of the standard
fields (``database_name``, ``operation_type``, identifier).
"""

import asyncio
import base64
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.constants import (
    OP_CLEANUP_ORPHANS,
    OP_EMBED_CHUNKS,
    OP_FETCH_URL,
    OP_GRAPH_CLEANUP,
    OP_IMPORT_ANALYSIS,
    OP_IMPORT_CCX,
    OP_IMPORT_COMMIT,
    OP_IMPORT_SITE,
    OP_INDEX_DOCUMENT,
    OP_INDEX_IMPORTED_NODES,
    OP_INDEX_IMPORTED_SOURCE,
    OP_REBUILD_SEARCH_INDEXES,
    OP_RESET_ALL,
    OP_RESET_KNOWLEDGE_BASE,
    QUEUE_LLM,
    QUEUE_OPERATIONS,
)
from chaoscypher_core.queue import queue_client


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite import SqliteAdapter
    from chaoscypher_core.app_config import Settings


logger = structlog.get_logger(__name__)


def _build_metadata(
    *,
    database_name: str,
    operation_type: str,
    extra_metadata: dict[str, Any] | None = None,
    **base_fields: Any,
) -> dict[str, Any]:
    """Assemble a standard metadata dict for enqueue helpers.

    Ensures ``database_name`` and ``operation_type`` are always present.
    Caller-supplied ``extra_metadata`` wins over built-in fields so that
    explicit overrides (rare) are honored, but will not drop the
    required scoping keys unless the caller deliberately set them to
    ``None`` — in which case we still restore them.
    """
    merged: dict[str, Any] = {
        "database_name": database_name,
        "operation_type": operation_type,
        **base_fields,
    }
    if extra_metadata:
        merged.update(extra_metadata)
    # Never let an override erase the required scoping keys.
    merged["database_name"] = database_name
    merged["operation_type"] = operation_type
    return merged


async def queue_import_ccx(
    file_content: bytes,
    *,
    database_name: str,
    merge: bool = False,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue CCX file import operation.

    Args:
        file_content: CCX file content bytes.
        database_name: Target database for the import — required for
            cancel-by-metadata scoping.
        merge: Whether to merge with existing graph or replace.
        priority: Task priority (0-100, higher = more priority).
        extra_metadata: Extra keys to merge into the task metadata
            (e.g., ``user_id``).

    Returns:
        Task ID for tracking.

    """
    encoded_content = base64.b64encode(file_content).decode("utf-8")
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_IMPORT_CCX,
        data={"file_content": encoded_content, "merge": merge},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_IMPORT_CCX,
            extra_metadata=extra_metadata,
        ),
    )


async def queue_import_analysis(
    file_id: str,
    file_info: dict[str, Any],
    analysis_depth: str,
    *,
    database_name: str,
    generate_embeddings: bool = True,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue import file analysis operation.

    Args:
        file_id: Import file ID.
        file_info: File information dictionary.
        analysis_depth: Analysis depth level.
        database_name: Target database — required for cancel-by-metadata
            scoping.
        generate_embeddings: Generate embeddings for entities.
        priority: Task priority (0-100, higher = more priority).
        extra_metadata: Extra keys to merge into the task metadata.

    Returns:
        Task ID for tracking.

    """
    data: dict[str, Any] = {
        "file_id": file_id,
        "file_info": file_info,
        "analysis_depth": analysis_depth,
        "generate_embeddings": generate_embeddings,
    }

    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_IMPORT_ANALYSIS,
        data=data,
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_IMPORT_ANALYSIS,
            extra_metadata=extra_metadata,
            file_id=file_id,
            source_id=file_id,
        ),
    )


async def queue_import_commit(
    file_id: str,
    commit_data: dict[str, Any],
    file_info: dict[str, Any],
    adapter: SqliteAdapter,
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue import commit operation (IDs-only queue payload).

    The large ``commit_data`` dict (entities,
    relationships, suggested templates — can be MB-scale for large
    documents) is persisted onto the source row via
    ``adapter.set_source_commit_payload`` BEFORE enqueue. The queue
    payload only carries the source id + file info, which keeps
    Valkey memory flat regardless of extraction size. The
    ``_import_commit_handler`` reads the payload back from the DB at
    dispatch time and clears it atomically with the commit
    transaction on success.

    Args:
        file_id: Source ID (doubles as commit payload key).
        commit_data: Data to commit to the graph. Persisted as the
            source's ``commit_payload`` TEXT column, not embedded in
            the queue message.
        file_info: File information dictionary.
        adapter: SQLite adapter — used to persist the commit payload
            before enqueueing. Required.
        database_name: Target database — required for cancel-by-metadata
            scoping and for the commit payload write.
        priority: Task priority (0-100, higher = more priority).
        extra_metadata: Extra keys to merge into the task metadata.

    Returns:
        Task ID for tracking.

    """

    # Offloaded to a worker thread so SafeSession._retry_delay
    # ``time.sleep`` calls during SQLITE_BUSY contention do not block
    # other in-flight handlers on the event loop (2026-05-23 perf fix).
    # ``commit_data`` is MB-scale for large documents, so the json.dumps
    # plus the TEXT UPDATE + COMMIT is the biggest write on this path.
    def _persist_commit_payload() -> None:
        """Store the commit payload on the source row (run in a worker thread)."""
        adapter.set_source_commit_payload(file_id, commit_data, database_name)

    await asyncio.to_thread(_persist_commit_payload)
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_IMPORT_COMMIT,
        data={
            "file_id": file_id,
            "file_info": file_info,
        },
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_IMPORT_COMMIT,
            extra_metadata=extra_metadata,
            file_id=file_id,
            source_id=file_id,
        ),
    )


async def queue_import_indexing(
    file_id: str,
    file_info: dict[str, Any],
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Queue document indexing (chunking + embeddings for RAG).

    This is a FAST operation (no LLM analysis, just chunking + embedding).
    Requires Valkey — the handler runs in the Neuron worker.

    Args:
        file_id: Import file ID.
        file_info: File information dictionary (filepath, file_type, filename).
        database_name: Target database — required for cancel-by-metadata
            scoping.
        priority: Task priority (0-100, higher = more priority).
        extra_metadata: Extra keys to merge into the task metadata.

    Returns:
        ``{"task_id": str, "status": "queued"}``.

    Raises:
        QueueUnavailableError: If queue server is not connected.

    """
    task_id = await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_INDEX_DOCUMENT,
        data={
            "file_id": file_id,
            "file_info": file_info,
        },
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_INDEX_DOCUMENT,
            extra_metadata=extra_metadata,
            file_id=file_id,
            source_id=file_id,
        ),
    )
    return {"task_id": task_id, "status": "queued"}


async def queue_fetch_url(
    url: str,
    *,
    options: dict[str, Any],
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue an async URL fetch + import on the Operations queue.

    The /sources/url Cortex route used to perform the WebScraper fetch
    inline, holding the HTTP connection open for the full remote round
    trip. This helper hands the work to the worker so the route can
    return 202 immediately.

    Args:
        url: HTTP/HTTPS URL to fetch. Caller must pre-validate
            ``url_safety`` — this helper does not.
        options: Forwarded as kwargs to ``upload_file`` after the fetch
            (extraction_depth, generate_embeddings, forced_domain,
            skip_duplicates, content_filtering, ...).
        database_name: Target database — required for cancel-by-metadata
            scoping.
        priority: Task priority (0-100).
        extra_metadata: Extra keys merged into task metadata.

    Returns:
        The queue task id.
    """
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_FETCH_URL,
        data={"url": url, "options": options},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_FETCH_URL,
            extra_metadata=extra_metadata,
            origin_url=url,
        ),
    )


async def queue_import_site(
    site_id: str,
    *,
    refresh: bool,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue a site import or refresh (``OP_IMPORT_SITE``) on the Operations queue.

    The worker discovers the site's pages again and imports (or, on a
    refresh, checks) each one through the URL import path. The payload is
    the site id: the address, upload options, pages to leave out and resume
    cursor live on the site row. A run that reaches ``web.site_run_max_seconds`` queues its own
    continuation here.

    Args:
        site_id: The ``source_sites`` row to run.
        refresh: A refresh of an imported site (changed pages re-imported,
            unlisted ones marked gone) rather than its first import.
        database_name: Target database — required for cancel-by-metadata
            scoping.
        priority: Task priority (0-100).
        extra_metadata: Extra keys merged into task metadata.

    Returns:
        The queue task id.
    """
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_IMPORT_SITE,
        data={"site_id": site_id, "refresh": refresh},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_IMPORT_SITE,
            extra_metadata=extra_metadata,
            site_id=site_id,
        ),
    )


async def queue_embed_chunks(
    source_id: str,
    file_info: dict[str, Any],
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue chunk-embedding operation on the LLM queue.

    This helper is used by ``handle_index_document`` after chunks have
    been persisted to hand off the LLM-bound embedding work to the LLM
    queue. The payload is ID-only — chunks are fetched from the database
    by the handler via ``adapter.list_unembedded_chunks`` — so the queue
    payload stays small regardless of document size.

    ``OP_EMBED_CHUNKS`` is idempotent: ``DocumentChunk.embedded_at`` is
    the resume checkpoint, so a re-dispatch after a crash re-embeds only
    the unembedded tail. Registering the handler with
    ``retry_on_crash=True`` is therefore safe.

    Args:
        source_id: Source being indexed (the chunks belong to this source).
        file_info: File metadata dict; ``auto_analyze`` is honored after
            embedding completes.
        database_name: Target database — required for cancel-by-metadata
            scoping. Without it, cancel_tasks_for_database cannot reach
            OP_EMBED_CHUNKS tasks.
        priority: Task priority (0-100, higher = more priority).
            Typically ``settings.priorities.background``; callers that
            indexed interactively can pass ``settings.priorities.interactive``.
        extra_metadata: Extra keys to merge into the task metadata on top
            of the standard fields (``database_name``, ``operation_type``,
            ``source_id``).

    Returns:
        Task ID for tracking.

    Raises:
        QueueUnavailableError: If queue server is not connected.
    """
    return await queue_client.enqueue_task(
        queue=QUEUE_LLM,
        operation=OP_EMBED_CHUNKS,
        data={
            "source_id": source_id,
            "file_info": file_info,
        },
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_EMBED_CHUNKS,
            extra_metadata=extra_metadata,
            source_id=source_id,
        ),
    )


async def queue_index_imported_source(
    source_id: str,
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue search-indexing of a freshly imported source on the LLM queue.

    A CCX import lands the graph + chunks but no chunk vectors, so an imported
    source is not searchable until its chunks are re-embedded and its node +
    chunk vectors are pushed into the search index. The worker import handler
    enqueues one of these per imported source after ``OP_IMPORT_CCX`` finishes.

    The payload is ID-only — the handler fetches the source's chunks and nodes
    from the database. ``OP_INDEX_IMPORTED_SOURCE`` is idempotent
    (``DocumentChunk.embedded_at`` is the embedding resume checkpoint, and the
    vector upserts are by id), so ``retry_on_crash=True`` is safe.

    Args:
        source_id: The imported source to make searchable.
        database_name: Target database — required for cancel-by-metadata scoping.
        priority: Task priority; typically ``settings.priorities.background``.
        extra_metadata: Extra keys merged into the task metadata.

    Returns:
        Task ID for tracking.

    Raises:
        QueueUnavailableError: If the queue server is not connected.
    """
    return await queue_client.enqueue_task(
        queue=QUEUE_LLM,
        operation=OP_INDEX_IMPORTED_SOURCE,
        data={"source_id": source_id},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_INDEX_IMPORTED_SOURCE,
            extra_metadata=extra_metadata,
            source_id=source_id,
        ),
    )


async def queue_index_imported_nodes(
    node_ids: list[str],
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
    reembed: bool = False,
) -> str:
    """Queue search-indexing of a list of nodes on the LLM queue.

    Lexicon (and CLI) imports land a knowledge graph with no source and no
    chunks, so ``OP_INDEX_IMPORTED_SOURCE`` doesn't apply — the imported nodes
    are re-embedded + indexed directly off this id list. A site page's re-import
    sends the nodes its interrupted search refresh left. Idempotent (nodes with
    a right-dimension vector are skipped unless ``reembed``, vector upserts are
    by id), so ``retry_on_crash=True`` is safe.

    Args:
        node_ids: The node ids to make searchable.
        database_name: Target database — required for cancel-by-metadata scoping.
        priority: Task priority; typically ``settings.priorities.background``.
        extra_metadata: Extra keys merged into the task metadata.
        reembed: Replace the vectors the nodes have: their text changed.

    Returns:
        Task ID for tracking.

    Raises:
        QueueUnavailableError: If the queue server is not connected.
    """
    return await queue_client.enqueue_task(
        queue=QUEUE_LLM,
        operation=OP_INDEX_IMPORTED_NODES,
        data={"node_ids": node_ids, **({"reembed": True} if reembed else {})},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_INDEX_IMPORTED_NODES,
            extra_metadata=extra_metadata,
        ),
    )


async def queue_template_embeddings(
    template_ids: list[str], *, database_name: str, settings: Settings
) -> str | None:
    """Queue new vectors for templates whose words changed, after their save is committed.

    Nothing to do without ids or with vector search off. A queue that cannot
    take the task is logged and does not fail the save: keyword search finds
    the templates, and the next regeneration embeds them.

    Args:
        template_ids: The templates to embed; the job leaves the others alone.
        database_name: The database that holds them.
        settings: Read for the vector switch and the task's priority.

    Returns:
        Task ID, or None when nothing was queued.
    """
    from chaoscypher_core.adapters.embedding.factory import vector_search_on

    if not template_ids or not vector_search_on(settings):
        return None
    operation = "regenerate_template_embeddings"
    try:
        return await queue_client.enqueue_task(
            queue=QUEUE_LLM,
            operation=operation,
            data={"database_name": database_name, "template_ids": template_ids},
            priority=settings.priorities.background,
            metadata=_build_metadata(database_name=database_name, operation_type=operation),
        )
    except Exception as error:
        logger.warning(
            "template_embeddings_not_queued",
            template_count=len(template_ids),
            error_type=type(error).__name__,
        )
        return None


async def queue_reset_knowledge_base(
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue a knowledge-base reset.

    Deletes source data, clears the knowledge graph, wipes import files,
    and resets search indices for ``database_name``. This used to run
    synchronously on the API thread (could take 30+ seconds on large
    datasets); the queue handler now runs it on the worker so the API
    returns immediately with a task id.

    Args:
        database_name: Target database for the reset.
        priority: Task priority (0-100).
        extra_metadata: Extra keys for cancel-by-metadata (e.g. user_id).

    Returns:
        Task ID for tracking.

    """
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_RESET_KNOWLEDGE_BASE,
        data={"database_name": database_name},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_RESET_KNOWLEDGE_BASE,
            extra_metadata=extra_metadata,
        ),
    )


async def queue_reset_all(
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue a nuclear reset (drop and recreate ``app.db``).

    Args:
        database_name: Target database for the nuclear reset.
        priority: Task priority (0-100).
        extra_metadata: Extra keys for cancel-by-metadata.

    Returns:
        Task ID for tracking.

    """
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_RESET_ALL,
        data={"database_name": database_name},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_RESET_ALL,
            extra_metadata=extra_metadata,
        ),
    )


async def queue_graph_cleanup(
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue a corrupt-node graph cleanup pass.

    Args:
        database_name: Target database for the cleanup.
        priority: Task priority (0-100).
        extra_metadata: Extra keys for cancel-by-metadata.

    Returns:
        Task ID for tracking.

    """
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_GRAPH_CLEANUP,
        data={"database_name": database_name},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_GRAPH_CLEANUP,
            extra_metadata=extra_metadata,
        ),
    )


async def queue_cleanup_orphans(
    *,
    database_name: str,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue a cleanup pass for orphaned graph items.

    Args:
        database_name: Target database for the cleanup.
        priority: Task priority (0-100).
        extra_metadata: Extra keys for cancel-by-metadata.

    Returns:
        Task ID for tracking.

    """
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_CLEANUP_ORPHANS,
        data={"database_name": database_name},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_CLEANUP_ORPHANS,
            extra_metadata=extra_metadata,
        ),
    )


async def queue_rebuild_search_indexes(
    *,
    database_name: str,
    regenerate: bool = False,
    priority: int = 50,
    extra_metadata: dict[str, Any] | None = None,
) -> str:
    """Queue search index rebuild operation.

    Args:
        database_name: Target database — required for cancel-by-metadata
            scoping.
        regenerate: If True, regenerate embeddings from text before
            rebuilding (auto-detected by API, not user-facing).
        priority: Task priority (0-100, higher = more priority).
        extra_metadata: Extra keys to merge into the task metadata.

    Returns:
        Task ID for tracking.

    """
    return await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation=OP_REBUILD_SEARCH_INDEXES,
        data={"regenerate": regenerate},
        priority=priority,
        metadata=_build_metadata(
            database_name=database_name,
            operation_type=OP_REBUILD_SEARCH_INDEXES,
            extra_metadata=extra_metadata,
        ),
    )
