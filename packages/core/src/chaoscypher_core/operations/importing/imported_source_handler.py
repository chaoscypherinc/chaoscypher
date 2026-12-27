# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Handlers: make freshly imported entities searchable.

A CCX import lands the graph (+ chunks for source-bearing packages) but no usable
vectors — the bundle carries node labels, not embeddings, and never chunk
embeddings — so imported entities can't be semantically searched until their
nodes are re-embedded and node + chunk vectors are pushed into the search index.

Two handlers cover the two import shapes, sharing one node-indexing helper:

* ``handle_index_imported_source`` — a SOURCE-bearing import (CCX with sources).
  Indexes the source's nodes, re-embeds its chunks, pushes chunk vectors, and
  finalizes the source's search status. It does NOT re-run extraction or regress
  the source's ``committed`` status — the two reasons ``OP_EMBED_CHUNKS`` can't be
  reused (``complete_indexing`` force-sets ``INDEXED`` and the embed handler
  auto-queues analysis).

* ``handle_index_imported_nodes`` — a KNOWLEDGE-ONLY import (lexicon, CLI). There
  is no source and there are no chunks, so the imported nodes are indexed
  directly off the id list the importer surfaces (``ImportStats.imported_node_ids``).

Order matters for the source path: nodes are indexed FIRST (so node search works
even if chunk re-embedding later fails), then chunks are embedded, then chunk
vectors are pushed. Vector pushes never fail the handler (the durable data is
the persisted embeddings); a failed push queues a ``pending_search_index`` row
for the search sweep and finalizes the source ``degraded``, while a chunk
embedding failure degrades and re-raises for a queue retry.
"""

from __future__ import annotations

from typing import Any

import structlog

from chaoscypher_core.app_config import get_settings
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.models import is_memory_source
from chaoscypher_core.ports.graph import pages_by_id
from chaoscypher_core.ports.search import attesting_sources
from chaoscypher_core.services.embedding_skips import SkippedText, tell_skipped
from chaoscypher_core.services.graph.memory.node_vectors import embed_node_texts
from chaoscypher_core.services.quality.counters import (
    mark_search_indexing_degraded,
    mark_search_indexing_indexed,
)
from chaoscypher_core.services.search.engine.index import index_source_chunk_vectors
from chaoscypher_core.utils.logging.privacy import private_text_if


logger = structlog.get_logger(__name__)


async def handle_index_imported_source(
    data: dict[str, Any],
    source_repository: Any,
    graph_repository: Any,
    indexing_service: Any,
    search_repository: Any | None = None,
    metadata: dict[str, Any] | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Re-embed a source's chunks and index its node + chunk vectors.

    A memory (a memory pack's source) is handled as private text: its vectors are not
    cached and no log quotes it.

    Args:
        data: Task data — must contain ``source_id``.
        source_repository: SqliteAdapter (chunks, status writes).
        graph_repository: GraphRepository (the source's nodes).
        indexing_service: IndexingService (exposes ``embedding_service``).
        search_repository: SearchRepository (vector index). Best-effort if None.
        metadata: Task metadata; ``database_name`` is read from here.
        task_id: Queue task id (unused; part of the handler contract).

    Returns:
        Result dict with per-stage counts.

    Raises:
        ValidationError: If ``source_id`` is missing/not a string.
    """
    source_id = data.get("source_id")
    if not isinstance(source_id, str):
        msg = "source_id must be a string"
        raise ValidationError(msg, field="source_id")

    database_name = (metadata or {}).get("database_name", "default")
    source = source_repository.get_source(source_id=source_id, database_name=database_name)
    with private_text_if(is_memory_source(source)):
        return await _index_imported_source(
            source_id,
            database_name,
            adapter=source_repository,
            graph_repository=graph_repository,
            indexing_service=indexing_service,
            search_repository=search_repository,
        )


async def _index_imported_source(
    source_id: str,
    database_name: str,
    *,
    adapter: Any,
    graph_repository: Any,
    indexing_service: Any,
    search_repository: Any | None,
) -> dict[str, Any]:
    """:func:`handle_index_imported_source`'s body, private when the source is a memory."""
    logger.info("index_imported_source_processing", source_id=source_id, database=database_name)

    # Pause guard. Enforcement is per handler — there is no dispatcher-level
    # gate — so this runs before the no-search-repo branch below, which
    # already writes to the source row.
    from chaoscypher_core.operations.pause_guard import check_paused

    pause_check = check_paused(
        source_id=source_id,
        database_name=database_name,
        adapter=adapter,
    )
    if pause_check.paused:
        logger.info(
            "handler_skipped_paused",
            handler="handle_index_imported_source",
            source_id=source_id,
            scope=pause_check.scope,
            reason=pause_check.reason,
        )
        # Nothing re-drives this on resume: imported sources land at
        # "committed", which SourceRecovery.NON_TERMINAL_STATUSES excludes,
        # so `resume_source` would not pick it up. Mark it degraded — the
        # same marker the no-search-repo branch below uses for the same
        # reason — so the source shows "search degraded" and the operator's
        # POST /api/v1/search/indexes clears it, rather than the skip being
        # silent and permanent.
        mark_search_indexing_degraded(
            adapter=adapter, source_id=source_id, database_name=database_name
        )
        return {"skipped": "paused"}

    if search_repository is None:
        # Nothing can be vector-indexed without the search repo; degrade so the
        # UI shows "search degraded" rather than a false "indexed".
        logger.warning("index_imported_source_no_search_repo", source_id=source_id)
        mark_search_indexing_degraded(
            adapter=adapter, source_id=source_id, database_name=database_name
        )
        return {"success": False, "source_id": source_id, "reason": "no_search_repository"}

    settings = get_settings()
    provider = getattr(indexing_service, "embedding_service", None)

    # 1. Re-embed + index the source's nodes first, so node search survives a
    #    later chunk-embedding failure.
    nodes = _fetch_source_nodes(graph_repository, source_id)
    skipped: list[SkippedText] = []  # what is too long to embed, told once at the end
    nodes_indexed, nodes_embedded = await _index_nodes(
        nodes,
        skipped=skipped,
        embedding_provider=provider,
        graph_repository=graph_repository,
        search_repository=search_repository,
        expected_dim=settings.search.vector_dimensions,
        adapter=adapter,
    )

    # 2. Re-embed unembedded chunks (the LLM-bound step). On failure, degrade +
    #    re-raise so the queue retries (embedded_at is the resume checkpoint).
    #    With no provider (vector search off) the chunks stay without vectors
    #    for ``rebuild-search --embed-missing``.
    try:
        unembedded = (
            adapter.list_unembedded_chunks(source_id=source_id, database_name=database_name)
            if provider is not None
            else []
        )
        embedded_count = (
            await indexing_service.embed_chunks(
                chunks=unembedded,
                source_id=source_id,
                database_name=database_name,
                chunk_status=None,  # the source arrived committed, and so did its chunks
                skipped=skipped,
            )
            if unembedded
            else 0
        )
    except Exception:
        logger.exception("index_imported_source_embed_failed", source_id=source_id)
        mark_search_indexing_degraded(
            adapter=adapter, source_id=source_id, database_name=database_name
        )
        raise

    # 3. Push chunk vectors into vec_search_chunks now that embeddings exist.
    #    Best-effort: the embeddings are durably persisted (step 2 stamped
    #    embedded_at), so a vector-push failure must NOT fail the handler — else
    #    the retry re-runs step 2 (a no-op now) and re-hits the same push error,
    #    leaving the source permanently un-finalized. Log, queue a
    #    pending_search_index row for the search sweep (it only drains rows
    #    that were enqueued) and let finalize run as ``degraded``.
    #    ``_index_nodes`` reports a failed node push as 0 of len(nodes).
    #    Both pushes write through the adapter's session: without one the
    #    search repository logs a failed write and reports nothing.
    retry_rows = (
        [{"item_id": n.id, "kind": "node", "source_id": source_id} for n in nodes]
        if nodes and nodes_indexed == 0
        else []
    )
    try:
        with adapter.transaction():
            chunks_indexed = index_source_chunk_vectors(
                adapter,
                search_repository,
                source_id,
                page_size=get_settings().batching.chunk_fetch_limit,
                session=adapter.session,
            )
    except Exception:
        logger.warning(
            "index_imported_source_chunk_vectors_failed", source_id=source_id, exc_info=True
        )
        chunks_indexed = 0
        # Chunk rows are keyed by source: the sweep re-indexes every chunk of it.
        retry_rows.append({"item_id": source_id, "kind": "chunk", "source_id": source_id})
    if retry_rows:
        try:
            with adapter.transaction():
                adapter.enqueue_pending_search_index(rows=retry_rows)
        except Exception:
            logger.exception("index_imported_source_retry_enqueue_failed", source_id=source_id)

    # 4. Finalize: indexing complete + search-indexed, keeping the source
    #    ``committed`` (do NOT call complete_indexing, which force-sets INDEXED).
    adapter.update_source_columns(
        source_id=source_id,
        database_name=database_name,
        updates={
            "indexing_complete": True,
            # keyword-only (no provider): "none" and 0, as the CLI's index path records
            "embedding_model": settings.embedding.model if provider is not None else "none",
            "embedding_dimensions": settings.search.vector_dimensions
            if provider is not None
            else 0,
        },
    )
    if retry_rows:
        mark_search_indexing_degraded(
            adapter=adapter, source_id=source_id, database_name=database_name
        )
    else:
        mark_search_indexing_indexed(
            adapter=adapter, source_id=source_id, database_name=database_name
        )

    tell_skipped(skipped, database_name=database_name)
    logger.info(
        "index_imported_source_completed",
        source_id=source_id,
        nodes_indexed=nodes_indexed,
        nodes_embedded=nodes_embedded,
        chunks_embedded=embedded_count,
        chunks_indexed=chunks_indexed,
    )
    return {
        "success": True,
        "source_id": source_id,
        "nodes_indexed": nodes_indexed,
        "nodes_embedded": nodes_embedded,
        "chunks_embedded": embedded_count,
        "chunks_indexed": chunks_indexed,
        "skipped_too_long": len(skipped),
    }


async def handle_index_imported_nodes(
    data: dict[str, Any],
    source_repository: Any,
    graph_repository: Any,
    indexing_service: Any,
    search_repository: Any | None = None,
    metadata: dict[str, Any] | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Re-embed + index a set of imported nodes by id (knowledge-only imports).

    Lexicon / CLI imports land a knowledge graph with NO source (and no chunks),
    so the source-scoped handler doesn't apply — the imported nodes are indexed
    directly off the id list the importer surfaced
    (``ImportStats.imported_node_ids``). Mirrors the node half of
    ``handle_index_imported_source``.

    Args:
        data: Task data — must contain ``node_ids`` (list[str]); ``reembed``
            (bool) replaces the vectors of nodes whose text changed.
        source_repository: SqliteAdapter (the session the index is written through).
        graph_repository: GraphRepository (the imported nodes).
        indexing_service: IndexingService (exposes ``embedding_service``).
        search_repository: SearchRepository (vector index). Best-effort if None.
        metadata: Task metadata; ``database_name`` is read from here.
        task_id: Queue task id (unused; part of the handler contract).

    Returns:
        Result dict with node counts.

    Raises:
        ValidationError: If ``node_ids`` is missing/not a list of strings.
    """
    node_ids = data.get("node_ids")
    if not isinstance(node_ids, list) or not all(isinstance(n, str) for n in node_ids):
        msg = "node_ids must be a list of strings"
        raise ValidationError(msg, field="node_ids")

    database_name = (metadata or {}).get("database_name", "default")
    logger.info("index_imported_nodes_processing", count=len(node_ids), database=database_name)

    if search_repository is None:
        logger.warning("index_imported_nodes_no_search_repo", count=len(node_ids))
        return {"success": False, "reason": "no_search_repository"}
    if not node_ids:
        return {"success": True, "nodes_indexed": 0, "nodes_embedded": 0}

    settings = get_settings()
    provider = getattr(indexing_service, "embedding_service", None)
    nodes = _fetch_nodes_by_ids(graph_repository, node_ids)
    if data.get("reembed"):
        for node in nodes:
            node.embedding = None  # in memory only: its old vector reads as missing
    skipped: list[SkippedText] = []  # what is too long to embed, told once at the end
    nodes_indexed, nodes_embedded = await _index_nodes(
        nodes,
        skipped=skipped,
        embedding_provider=provider,
        graph_repository=graph_repository,
        search_repository=search_repository,
        expected_dim=settings.search.vector_dimensions,
        adapter=source_repository,
    )

    tell_skipped(skipped, database_name=database_name)
    logger.info(
        "index_imported_nodes_completed",
        nodes_indexed=nodes_indexed,
        nodes_embedded=nodes_embedded,
    )
    return {
        "success": True,
        "nodes_indexed": nodes_indexed,
        "nodes_embedded": nodes_embedded,
        "skipped_too_long": len(skipped),
    }


async def index_imported_package(
    *,
    imported_source_ids: list[str],
    imported_node_ids: list[str],
    storage_adapter: Any,
    graph_repository: Any,
    indexing_service: Any,
    search_repository: Any,
    database_name: str,
) -> dict[str, int]:
    """Index a whole import inline — the queue-less twin of the worker enqueues.

    The worker follows a CCX import with one ``OP_INDEX_IMPORTED_SOURCE`` per
    source and an ``OP_INDEX_IMPORTED_NODES`` for source-less knowledge. The
    CLI (``mount``) and the compose merger have no queue, so they run the
    same two passes here, in order: every imported source (its nodes and its
    chunks), then only the imported nodes that belong to none of those
    sources, so nothing is embedded twice.

    Returns:
        ``{"sources_indexed", "nodes_indexed"}`` counts.
    """
    metadata = {"database_name": database_name}
    imported_sources = set(imported_source_ids)

    for source_id in imported_source_ids:
        await handle_index_imported_source(
            data={"source_id": source_id},
            source_repository=storage_adapter,
            graph_repository=graph_repository,
            indexing_service=indexing_service,
            search_repository=search_repository,
            metadata=metadata,
        )

    remaining = node_ids_outside_sources(graph_repository, imported_node_ids, imported_source_ids)
    nodes_indexed = 0
    if remaining:
        result = await handle_index_imported_nodes(
            data={"node_ids": remaining},
            source_repository=storage_adapter,
            graph_repository=graph_repository,
            indexing_service=indexing_service,
            search_repository=search_repository,
            metadata=metadata,
        )
        nodes_indexed = int(result.get("nodes_indexed", 0))

    return {"sources_indexed": len(imported_sources), "nodes_indexed": nodes_indexed}


async def _index_nodes(
    nodes: list[Any],
    *,
    embedding_provider: Any,
    graph_repository: Any,
    search_repository: Any,
    expected_dim: int,
    adapter: Any,
    skipped: list[SkippedText],
) -> tuple[int, int]:
    """Re-embed (best-effort) + vector-index imported nodes, written through ``adapter``'s session.

    Imported nodes arrive WITHOUT usable vectors (the bundle carries node labels,
    not embeddings), so generate real embeddings before indexing — else
    ``vec_search_nodes`` stays empty and semantic entity search / node-similarity
    GraphRAG seeding don't work. FTS keyword entity search works regardless, so
    node embedding is best-effort. Shared by both import handlers.

    Returns ``(nodes_indexed, nodes_embedded)``.
    """
    if not nodes:
        return 0, 0
    embedded = await _reembed_nodes(
        nodes, embedding_provider, graph_repository, expected_dim, skipped
    )
    # Best-effort vector push: node embeddings are durably persisted, so a
    # vec_search push failure must not fail the caller (FTS still works; the ANN
    # index can be rebuilt). Otherwise the source handler never reaches finalize.
    try:
        with adapter.transaction():
            search_repository.index_nodes_batch(nodes, session=adapter.session)
        indexed = len(nodes)
    except Exception:
        logger.warning("index_imported_nodes_vector_push_failed", exc_info=True)
        indexed = 0
    return indexed, embedded


def _fetch_source_nodes(graph_repository: Any, source_id: str) -> list[Any]:
    """Page through all of a source's nodes (with embeddings) as Node models, by id (``pages_by_id``)."""
    page_size = get_settings().batching.chunk_fetch_limit
    return [
        node
        for page in pages_by_id(
            lambda after: graph_repository.list_nodes(
                source_ids=[source_id],
                after_id=after,
                limit=page_size,
                include_embedding=True,
            ),
            page_size,
        )
        for node in page
    ]


def node_ids_outside_sources(
    graph_repository: Any, node_ids: list[str], source_ids: list[str]
) -> list[str]:
    """Return the ids among ``node_ids`` whose node none of ``source_ids`` attests.

    ``OP_INDEX_IMPORTED_SOURCE`` indexes the nodes a source attests
    (``list_nodes(source_ids=...)``, its membership, #795);
    the nodes left over (a knowledge-only package, or uncited nodes of a
    multi-source one) need ``OP_INDEX_IMPORTED_NODES`` instead.
    """
    sources = set(source_ids)
    return [
        node.id
        for node in _fetch_nodes_by_ids(graph_repository, node_ids)
        if not sources.intersection(attesting_sources(node))
    ]


def _fetch_nodes_by_ids(graph_repository: Any, node_ids: list[str]) -> list[Any]:
    """Fetch nodes (with embeddings) by id, paged to bound the SQL ``IN`` size."""
    page_size = get_settings().batching.chunk_fetch_limit
    nodes: list[Any] = []
    for start in range(0, len(node_ids), page_size):
        nodes.extend(graph_repository.get_nodes_batch(node_ids[start : start + page_size]))
    return nodes


async def _reembed_nodes(
    nodes: list[Any],
    embedding_provider: Any,
    graph_repository: Any,
    expected_dim: int,
    skipped: list[SkippedText] | None = None,
) -> int:
    """Generate real embeddings for imported nodes and persist them.

    Embed each node's text and write the vector onto ``graph_nodes.embedding`` (a
    JSON ``list[float]`` column — NOT base64) so the subsequent
    ``index_nodes_batch`` pushes it. Best-effort: FTS keyword entity search works
    regardless. Idempotent — nodes that already carry a right-dimension vector
    are skipped, so a retry is cheap. Writes are batched into one transaction.
    A node whose text is too long for the model goes into ``skipped``, without a
    vector, and the others are embedded.

    Returns the number of nodes (re)embedded.
    """
    if embedding_provider is None:
        return 0
    pending = [n for n in nodes if not (n.embedding and len(n.embedding) == expected_dim)]
    if not pending:
        return 0
    try:
        vectors = await embed_node_texts(
            graph_repository, pending, embedding_provider, skipped=skipped
        )
    except Exception:
        logger.warning("index_imported_node_embed_failed", exc_info=True)
        return 0

    if len(vectors) != len(pending):
        # A well-behaved provider returns one vector per text; a short list means
        # the tail nodes silently stay vectorless (FTS-only). Surface it.
        logger.warning(
            "index_imported_node_embed_count_mismatch",
            requested=len(pending),
            returned=len(vectors),
        )
    updates: dict[str, list[float]] = {}
    for node, vector in zip(pending, vectors, strict=False):
        if not vector or len(vector) != expected_dim:
            continue  # a failed/empty vector or dim mismatch would only schedule_reindex
        node.embedding = vector  # in-memory, so the node index_nodes_batch sees is fresh
        updates[node.id] = vector
    if updates:
        graph_repository.update_node_embeddings_batch(updates)  # one txn, not N writes
    return len(updates)
