# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Search Service for chaoscypher-engine.

Business logic for search operations with node and chunk hydration.
"""

from typing import TYPE_CHECKING, Any, cast

import structlog

from chaoscypher_core.exceptions import OperationError
from chaoscypher_core.models import SourceStatus
from chaoscypher_core.ports.search import attesting_sources
from chaoscypher_core.services.embedding_skips import SkippedText, embed_readable, skipped_note


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite import SqliteAdapter
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol
    from chaoscypher_core.ports.index import IndexingProtocol
    from chaoscypher_core.ports.search import SearchRepositoryProtocol
    from chaoscypher_core.ports.storage_sources import SourceStorageProtocol
    from chaoscypher_core.settings import EngineSettings

logger = structlog.get_logger(__name__)

# Nodes per embedding wave when no settings are wired (mirrors the default of
# ``BatchingSettings.embedding_batch_size``, which drives it when they are).
_DEFAULT_EMBED_WAVE_SIZE = 512


def _skipped_note(count: int) -> str:
    """What a rebuild's message adds when it left stored vectors out."""
    return f", {count} skipped (unreadable or of another dimension)" if count else ""


class SearchService:
    """Service for search business logic with node and chunk hydration.

    Handles keyword, semantic, and hybrid search across both:
    - Graph nodes (entities in the knowledge graph)
    - Document chunks (RAG indexed documents)
    """

    def __init__(
        self,
        search_repository: SearchRepositoryProtocol,
        graph_repository: GraphRepositoryProtocol,
        indexing_repository: IndexingProtocol,
        source_repository: SourceStorageProtocol,
        sources_repository: SourceStorageProtocol | None = None,
        settings: EngineSettings | None = None,
        default_embedding_callback: Any = None,
    ):
        """Initialize search service.

        Args:
            search_repository: SearchRepository implementation
            graph_repository: GraphRepository implementation (for node hydration)
            indexing_repository: IndexingProtocol implementation (for chunk hydration)
            source_repository: SourceStorageProtocol implementation (for source metadata)
            sources_repository: SourceStorageProtocol for checking source enabled status
            settings: Engine settings for database name and batching configuration
            default_embedding_callback: Default callback for generating query
                embeddings in semantic/hybrid search. When provided, callers
                don't need to pass ``embedding_provider_callback`` explicitly.

        """
        self.search_repository = search_repository
        self.graph_repository = graph_repository
        self.indexing_repository = indexing_repository
        self.source_repository = source_repository
        self.sources_repository = sources_repository
        self.settings = settings
        self.database_name = settings.current_database if settings else "default"
        self._default_embedding_callback = default_embedding_callback

    @classmethod
    def from_engine(cls, engine: Any) -> SearchService:
        """Create a SearchService wired from an Engine instance.

        Args:
            engine: Engine instance with search_repository, graph_repository,
                storage_adapter, and settings.

        Returns:
            SearchService with all dependencies injected.

        """
        # The Engine's embedding callback, only when the engine has a provider
        # (none with vector search off: semantic and hybrid run keyword-only)
        callback = (
            getattr(engine, "_default_embed_callback", None)
            if getattr(engine, "embedding_service", None) is not None
            else None
        )
        return cls(
            search_repository=engine.search_repository,
            graph_repository=engine.graph_repository,
            indexing_repository=engine.storage_adapter,
            source_repository=engine.storage_adapter,
            sources_repository=engine.storage_adapter,
            settings=engine.settings,
            default_embedding_callback=callback,
        )

    @classmethod
    def from_adapter(
        cls,
        adapter: SqliteAdapter,
        settings: EngineSettings,
        *,
        search_repository: SearchRepositoryProtocol,
        graph_repository: GraphRepositoryProtocol | None = None,
        default_embedding_callback: Any = None,
    ) -> SearchService:
        """Create a SearchService from a storage adapter.

        Wires the adapter into protocol slots (IndexingProtocol,
        SourceStorageProtocol) that it already implements.  Graph repository
        is created from the adapter session if not provided.

        Args:
            adapter: SqliteAdapter (or compatible) implementing
                IndexingProtocol and SourceStorageProtocol.
            settings: Engine settings.
            search_repository: SearchRepository instance (required — needs
                SQLAlchemy engine that the adapter doesn't expose directly).
            graph_repository: Optional GraphRepository override.
            default_embedding_callback: Optional embedding callback for
                semantic search queries.

        Returns:
            Configured SearchService.

        Raises:
            OperationError: If ``graph_repository`` is not provided and
                ``adapter.session`` is None (i.e. ``adapter.connect()`` has
                not been called).

        Example:
            from chaoscypher_core import SearchService, SqliteAdapter, EngineSettings
            from chaoscypher_core.adapters.sqlite.repos import SearchRepository

            adapter = SqliteAdapter("app.db", "default")
            search_repo = SearchRepository(db_engine, 1024, "model-name")
            service = SearchService.from_adapter(
                adapter, EngineSettings(), search_repository=search_repo,
            )

        """
        if graph_repository is None:
            from chaoscypher_core.repo_factories import get_transaction_graph_repository

            if adapter.session is None:
                msg = "SqliteAdapter.session is None — call adapter.connect() first."
                raise OperationError(msg, operation="connect")
            graph_repository = get_transaction_graph_repository(adapter, settings.current_database)
        return cls(
            search_repository=search_repository,
            graph_repository=graph_repository,
            indexing_repository=adapter,
            # SqliteAdapter satisfies SourceStorageProtocol structurally via
            # its sources mixin; mypy can't see that the adapter mixin's
            # get_source matches the protocol exactly.
            source_repository=cast("SourceStorageProtocol", adapter),
            sources_repository=adapter,
            settings=settings,
            default_embedding_callback=default_embedding_callback,
        )

    def _get_enabled_source_ids(self) -> set[str]:
        """Get IDs of all enabled sources.

        Returns:
            Set of source IDs that are enabled. Empty set if sources_repository not available.

        """
        if not self.sources_repository:
            return set()  # No filtering if repository not available

        # Single-column id projection. The list_sources fallback below runs
        # the full 57-column projection + COUNT + stage-progress hydration
        # at the 100k bulk page size on EVERY search — keep it only for
        # repositories that predate list_enabled_source_ids.
        if hasattr(self.sources_repository, "list_enabled_source_ids"):
            return self.sources_repository.list_enabled_source_ids()

        sources_list, _ = self.sources_repository.list_sources(
            enabled="enabled",
            page=1,
            page_size=self.settings.batching.chunk_fetch_limit if self.settings else 10000,
        )
        return {s["id"] for s in sources_list}

    def _hydrate_nodes(
        self, node_ids: list[str], enabled_source_ids: set[str] | None
    ) -> dict[str, Any]:
        """Fetch nodes in batch and filter by enabled sources.

        Args:
            node_ids: List of node IDs to fetch.
            enabled_source_ids: Set of enabled source IDs for filtering, or None to skip.

        Returns:
            Dict mapping node ID to node object (filtered).

        """
        if not node_ids:
            return {}

        nodes_dict: dict[str, Any] = {}
        # Hydration reads only id/properties/source_id — skip the 1024-float
        # embedding decode per node (the batch's dominant cost).
        nodes = self.graph_repository.get_nodes_batch(node_ids, include_embedding=False)
        for node in nodes:
            if enabled_source_ids is not None:
                # Filter by the canonical ``source_id`` COLUMN (a real FK), not
                # the ``source_document_id`` property. An IMPORTED node's
                # property holds the ORIGINAL export-machine source id (stale —
                # never a local source), while its source_id column is re-pointed
                # to the local imported source. Filtering on the property wrongly
                # dropped every imported node from search even though its source
                # is enabled. Fall back to the property only for legacy nodes
                # that predate a populated source_id column. A merged node is
                # attested by each of its member sources and stays while any of
                # them is enabled (#795, D7).
                sources = attesting_sources(node)
                if not sources and node.properties and node.properties.get("source_document_id"):
                    sources = [node.properties["source_document_id"]]
                if sources and not any(sid in enabled_source_ids for sid in sources):
                    logger.debug(
                        "node_filtered_disabled_source",
                        node_id=node.id,
                        source_ids=sources,
                    )
                    continue
            nodes_dict[node.id] = node
        return nodes_dict

    def _hydrate_chunks(
        self, chunk_ids: list[str], enabled_source_ids: set[str] | None
    ) -> dict[str, dict[str, Any]]:
        """Fetch chunks, enrich with source metadata, and filter by enabled sources.

        Args:
            chunk_ids: List of chunk UUIDs to fetch.
            enabled_source_ids: Set of enabled source IDs for filtering, or None to skip.

        Returns:
            Dict mapping chunk UUID to enriched chunk data (filtered).

        """
        if not chunk_ids:
            return {}

        chunks_dict: dict[str, dict[str, Any]] = {}
        # One SELECT for the whole result page (mirrors _hydrate_nodes'
        # get_nodes_batch), then one narrow filename SELECT per database
        # (normally one) — not a full get_source per distinct source, which
        # hydrated ~160 columns plus a stage-progress query to read a filename.
        chunk_rows = self.indexing_repository.get_chunks_by_ids_batch(chunk_ids)
        chunks_by_id = {row["id"]: row for row in chunk_rows}
        source_ids_by_db: dict[str, set[str]] = {}
        for row in chunk_rows:
            if row.get("source_id") and row.get("database_name"):
                source_ids_by_db.setdefault(row["database_name"], set()).add(row["source_id"])
        filenames_by_db = {
            db: self.source_repository.get_source_filenames_by_ids(sorted(ids), db)
            for db, ids in source_ids_by_db.items()
        }
        for chunk_id in chunk_ids:
            chunk_data = chunks_by_id.get(chunk_id)
            if not chunk_data:
                continue

            source_id = chunk_data.get("source_id")
            database_name = chunk_data.get("database_name")

            filename = "Unknown"
            if source_id and database_name:
                filename = filenames_by_db[database_name].get(source_id, "Unknown")
            else:
                logger.warning(
                    "chunk_missing_source_reference",
                    chunk_id=chunk_id,
                    source_id=source_id,
                    database_name=database_name,
                    hint="Chunk may need re-import to link to source",
                )

            if (
                enabled_source_ids is not None
                and source_id is not None
                and source_id not in enabled_source_ids
            ):
                logger.debug(
                    "chunk_filtered_disabled_source",
                    chunk_id=chunk_id,
                    source_id=source_id,
                )
                continue

            chunks_dict[chunk_id] = {
                **chunk_data,
                "filename": filename,
                "source_id": source_id,
            }
        return chunks_dict

    def _build_search_results(
        self,
        results: list[tuple[str, float]],
        search_type: str,
        include_disabled_sources: bool = False,
    ) -> dict[str, Any]:
        """Build standardized search results from IDs and scores.

        Handles both graph nodes and document chunks (distinguished by "chunk:" prefix).

        Args:
            results: List of (id, score) tuples (can be node_id or "chunk:uuid")
            search_type: Type of search performed (keyword, semantic, hybrid)
            include_disabled_sources: If False, filters out results from disabled sources

        Returns:
            Dictionary with keys:
                - data: List of search result dicts (with 'node' or 'chunk', 'score', 'result_type')
                - type: Search type

        """
        # Get enabled source IDs for filtering
        enabled_source_ids: set[str] | None = None
        if not include_disabled_sources and self.sources_repository:
            enabled_source_ids = self._get_enabled_source_ids()

        # Separate node IDs from chunk IDs
        node_ids = []
        chunk_ids = []
        for result_id, _ in results:
            if result_id.startswith("chunk:"):
                chunk_ids.append(result_id[6:])
            else:
                node_ids.append(result_id)

        logger.info(
            "search_results_built",
            total_results=len(results),
            node_count=len(node_ids),
            chunk_count=len(chunk_ids),
            search_type=search_type,
        )

        # Hydrate nodes and chunks
        nodes_dict = self._hydrate_nodes(node_ids, enabled_source_ids)
        chunks_dict = self._hydrate_chunks(chunk_ids, enabled_source_ids)

        # Per-node edge counts so the omnibar / search results can show real
        # connection numbers instead of a hardcoded 0. Computed for the
        # filtered set so disabled-source nodes drop out cleanly.
        node_edge_counts: dict[str, int] = (
            self.graph_repository.count_edges_per_node(list(nodes_dict.keys()))
            if nodes_dict
            else {}
        )

        # Build mixed results list preserving original score order
        search_results = []
        for result_id, score in results:
            if result_id.startswith("chunk:"):
                chunk_uuid = result_id[6:]
                if chunk_uuid in chunks_dict:
                    chunk_data = chunks_dict[chunk_uuid]
                    search_results.append(
                        {
                            "chunk": {
                                "chunk_id": chunk_data["id"],
                                "source_id": chunk_data.get("source_id"),
                                "chunk_index": chunk_data["chunk_index"],
                                "content": chunk_data["content"],
                                "page_number": chunk_data.get("page_number"),
                                "start_time": chunk_data.get("start_time"),
                                "end_time": chunk_data.get("end_time"),
                                "section": chunk_data.get("section"),
                                "filename": chunk_data["filename"],
                            },
                            "score": score,
                            "result_type": "chunk",
                        }
                    )
            elif result_id in nodes_dict:
                node = nodes_dict[result_id]
                search_results.append(
                    {
                        "node": {
                            "id": node.id,
                            "template_id": node.template_id,
                            "label": node.label,
                            "properties": node.properties,
                            "position": node.position,
                            "embedding": node.embedding,
                            "created_at": node.created_at,
                            "updated_at": node.updated_at,
                            "edge_count": node_edge_counts.get(node.id, 0),
                        },
                        "score": score,
                        "result_type": "node",
                    }
                )

        return {"data": search_results, "type": search_type}

    def keyword_search(
        self, query: str, limit: int = 10, include_disabled_sources: bool = False
    ) -> dict[str, Any]:
        """Perform keyword search.

        Args:
            query: Search query
            limit: Maximum results
            include_disabled_sources: If True, include results from disabled sources

        Returns:
            Dict with 'data' (list of results) and 'type' (search type)

        """
        results = self.search_repository.keyword_search(query, limit=limit)
        return self._build_search_results(results, "keyword", include_disabled_sources)

    async def semantic_search(
        self,
        query: str,
        limit: int = 10,
        embedding_provider_callback: Any = None,
        include_disabled_sources: bool = False,
    ) -> dict[str, Any]:
        """Perform semantic/vector search.

        Args:
            query: Search query
            limit: Maximum results
            embedding_provider_callback: Optional callback for generating query embedding.
                Falls back to the default callback injected at construction time.
            include_disabled_sources: If True, include results from disabled sources

        Returns:
            Dict with 'data' (list of results) and 'type' (search type)

        """
        callback = embedding_provider_callback or self._default_embedding_callback
        results = await self.search_repository.semantic_search(
            query, k=limit, embedding_provider_callback=callback
        )
        return self._build_search_results(results, "semantic", include_disabled_sources)

    async def hybrid_search(
        self,
        query: str,
        limit: int = 10,
        embedding_provider_callback: Any = None,
        min_similarity: float = 0.55,
        include_disabled_sources: bool = False,
    ) -> dict[str, Any]:
        """Perform hybrid search: keyword and semantic rankings fused by reciprocal rank.

        A keyword arm runs over nodes and over chunks, and a semantic arm keeps
        hits of at least ``min_similarity``; the repository fuses the rankings
        by reciprocal rank, scaled so a result ranked first in every arm scores
        1.0 (rank, not score, is merged). Queries under 3 characters, and any search error,
        fall back to keyword-only.

        Args:
            query: Search query
            limit: Maximum results
            embedding_provider_callback: Optional callback for generating query embedding.
                Falls back to the default callback injected at construction time.
            min_similarity: Minimum similarity score to consider a result relevant
            include_disabled_sources: If True, include results from disabled sources

        Returns:
            Dict with 'data' (list of results) and 'type' (search type)

        """
        callback = embedding_provider_callback or self._default_embedding_callback
        results = await self.search_repository.hybrid_search(
            query,
            k=limit,
            embedding_provider_callback=callback,
            min_similarity=min_similarity,
        )
        return self._build_search_results(results, "hybrid", include_disabled_sources)

    def get_stats(self) -> dict[str, Any]:
        """Get search index statistics.

        Returns:
            Dict with index stats (nodes_indexed, chunks_indexed, etc.)

        """
        stats: dict[str, Any] = self.search_repository.get_index_stats()
        return stats

    def rebuild_indexes(self) -> dict[str, Any]:
        """Rebuild keyword, vector, and chunk search indexes from what the database stores.

        All or nothing: a failure raises and leaves the old indexes serving
        (``SearchRepositoryProtocol.rebuild_all_indices``).

        Returns:
            Dict with rebuild stats for nodes and chunks.

        """
        logger.info("search_rebuild_started")
        counts = self.search_repository.rebuild_all_indices()
        message = (
            f"Rebuilt indexes: {counts.nodes} nodes "
            f"({counts.node_vectors} with embeddings), "
            f"{counts.chunk_vectors} chunk embeddings{_skipped_note(counts.skipped)}"
        )
        logger.info("search_rebuild_completed", message=message)

        return {
            "success": True,
            "total_nodes": counts.nodes,
            "nodes_with_embeddings": counts.node_vectors,
            "chunks_indexed": counts.chunk_vectors,
            "vectors_skipped": counts.skipped,
            "message": message,
        }

    async def rebuild_with_regeneration(
        self,
        indexing_service: Any = None,
    ) -> dict[str, Any]:
        """Regenerate all embeddings and rebuild search indexes.

        When the embedding model or dimensions have changed, stored
        embeddings are stale. This method re-runs the indexing pipeline
        for each committed source to generate fresh embeddings with
        the current model, then rebuilds the vector search index.

        Args:
            indexing_service: IndexingService for regenerating chunk
                embeddings. Required for regeneration.

        Returns:
            Dict with success, sources_regenerated, total_nodes,
            nodes_with_embeddings, chunks_indexed, message. With vector
            search off (the service has no provider) nothing is regenerated:
            the indexes are rebuilt from what is stored, and the reindex flag
            stays for a rebuild once it is on again.

        """
        if indexing_service is not None and indexing_service.embedding_service is None:
            logger.info("rebuild_regeneration_skipped_vector_search_off")
            return {
                **self.rebuild_indexes(),
                "regenerated": False,
                "sources_regenerated": 0,
                "regeneration_errors": 0,
            }

        sources_regenerated = 0
        regeneration_errors = 0
        too_long: list[SkippedText] = []  # left without a vector; no reason to run again

        # Phase 1: Regenerate chunk embeddings if indexing_service is available
        if indexing_service and self.sources_repository:
            sources_list, _ = self.sources_repository.list_sources(
                status=SourceStatus.COMMITTED,
                page=1,
                page_size=(self.settings.batching.chunk_fetch_limit if self.settings else 10000),
            )

            for source in sources_list:
                source_id = source["id"]
                try:
                    await indexing_service.create_index(source_id, skipped=too_long)
                    sources_regenerated += 1
                    logger.info(
                        "rebuild_source_reembedded",
                        source_id=source_id,
                        filename=source.get("filename"),
                    )
                except Exception as e:
                    regeneration_errors += 1
                    logger.warning(
                        "rebuild_source_reembed_failed",
                        source_id=source_id,
                        error=str(e),
                    )

        # Phase 1.5: Regenerate node embeddings if an embedding callback is available
        nodes_reembedded = 0
        node_reembed_failures = 0
        if indexing_service and self.graph_repository:
            embedding_callback = getattr(indexing_service, "embedding_service", None)
            if embedding_callback:
                all_nodes = self.graph_repository.list_nodes(
                    limit=self.settings.batching.chunk_fetch_limit if self.settings else 100000,
                    include_disabled_sources=True,
                    # Re-embedding regenerates the vector from label + properties,
                    # so the existing embedding is never read — skip loading it.
                    include_embedding=False,
                )
                # Batch instead of an embed + SELECT/UPDATE/COMMIT/refresh per
                # node, but slice into waves so a failure is survivable:
                # `batch_embed` fails as a unit, and N here is every node in the
                # graph, so one all-or-nothing call would throw away the whole
                # re-embed on a single transient error.
                wave_size = (
                    self.settings.batching.embedding_batch_size
                    if self.settings
                    else _DEFAULT_EMBED_WAVE_SIZE
                )
                for start in range(0, len(all_nodes), wave_size):
                    wave = all_nodes[start : start + wave_size]
                    before = len(too_long)
                    written = await self._reembed_node_wave(wave, embedding_callback, too_long)
                    nodes_reembedded += written
                    node_reembed_failures += len(wave) - written - (len(too_long) - before)
                if nodes_reembedded:
                    logger.info(
                        "rebuild_nodes_reembedded",
                        nodes_reembedded=nodes_reembedded,
                        total_nodes=len(all_nodes),
                    )

        # Phase 2: Rebuild per-type vec0 indexes from freshly generated embeddings
        rebuild_result = self.rebuild_indexes()

        # Phase 3: Clear the reindex flag (in-memory + persisted) — but only
        # when every re-embed landed. The flag is the sole record that stored
        # vectors predate the current model; clearing it after a failed
        # re-embed routes every later rebuild to the fast path forever.
        if regeneration_errors or node_reembed_failures:
            logger.warning(
                "rebuild_reindex_flag_kept",
                regeneration_errors=regeneration_errors,
                node_reembed_failures=node_reembed_failures,
            )
        elif hasattr(self.search_repository, "clear_reindex_flag"):
            self.search_repository.clear_reindex_flag()

        return {
            "success": rebuild_result.get("success", True),
            "regenerated": True,
            "sources_regenerated": sources_regenerated,
            "regeneration_errors": regeneration_errors,
            "total_nodes": rebuild_result.get("total_nodes", 0),
            "nodes_with_embeddings": rebuild_result.get("nodes_with_embeddings", 0),
            "chunks_indexed": rebuild_result.get("chunks_indexed", 0),
            "vectors_skipped": rebuild_result["vectors_skipped"],
            "skipped_texts": too_long,
            "message": (
                f"Regenerated embeddings for {sources_regenerated} sources, "
                f"indexed {rebuild_result.get('chunks_indexed', 0)} chunks"
                f"{_skipped_note(rebuild_result['vectors_skipped'])}"
                f"{'. ' + skipped_note(too_long) if too_long else ''}"
            ),
        }

    async def _reembed_node_wave(
        self, nodes: list[Any], embedding_callback: Any, skipped: list[SkippedText]
    ) -> int:
        """Re-embed one wave of nodes and persist it; returns rows written.

        One ``batch_embed`` (the provider chunks it into API calls internally)
        and one ``update_node_embeddings_batch`` transaction — the shape
        ``operations/importing/imported_source_handler._reembed_nodes`` uses.

        A node whose text is longer than the model may read goes into ``skipped``
        and loses its old vector, which is another model's; the others go on. Any
        other failure costs the wave, not the node: ``batch_embed`` is all or
        nothing. Waving is what keeps one transient error from costing the whole
        graph's re-embed.
        """
        # The text the node was embedded with at import (name, aliases,
        # description, properties): a rebuild must not move the vector. It
        # used the label plus every string property until 2026-10-04, which
        # dropped the aliases and embedded the commit's bookkeeping.
        from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
            node_embedding_text,
        )

        texts = [node_embedding_text(node) for node in nodes]

        try:
            embeddings, refused = await embed_readable(embedding_callback, texts)
        except Exception as e:
            logger.warning(
                "rebuild_node_reembed_failed",
                node_count=len(texts),
                error=str(e),
            )
            return 0

        if len(embeddings) != len(nodes):
            # A well-behaved provider returns one vector per text; a short list
            # silently leaves the tail nodes vectorless.
            logger.warning(
                "rebuild_node_reembed_count_mismatch",
                requested=len(nodes),
                returned=len(embeddings),
            )

        updates: dict[str, list[float]] = {}
        for i, (node, vector) in enumerate(zip(nodes, embeddings, strict=False)):
            if i in refused:
                skipped.append(SkippedText.of("node", node.id, node.label, texts[i], refused[i]))
                continue
            if not vector:
                logger.warning(
                    "rebuild_node_reembed_failed",
                    node_id=node.id,
                    error="empty embedding returned",
                )
                continue
            updates[node.id] = vector

        try:
            if refused:
                self.graph_repository.clear_node_embeddings([nodes[i].id for i in refused])
            if not updates:
                return 0
            written: int = self.graph_repository.update_node_embeddings_batch(updates)
        except Exception as e:
            logger.warning(
                "rebuild_node_reembed_write_failed",
                node_count=len(updates),
                error=str(e),
            )
            return 0
        return written
