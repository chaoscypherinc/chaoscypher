# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Node Tool Handlers.

Handles node search, retrieval, creation, update, and deletion operations.

Extracted from tool_executor.py for SRP compliance.
"""

from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.models import Node, NodeCreate, NodeUpdate
from chaoscypher_core.ports.search import item_in_source_scope
from chaoscypher_core.services.graph.management.release import reembed_nodes
from chaoscypher_core.services.graph.memory.supersession import delete_node
from chaoscypher_core.services.graph.resolution.person_edits import refused
from chaoscypher_core.services.sources.tags import TagRuleError, filter_tag_scope
from chaoscypher_core.services.workflows.tools.engine.chunk_hydration import (
    assign_chunk_aliases,
    chunk_source_filenames,
    chunk_source_titles,
    clean_chunk_metadata,
    format_chunk_content,
)
from chaoscypher_core.services.workflows.tools.engine.handlers.decorators import tool_handler
from chaoscypher_core.services.workflows.tools.engine.handlers.source_scope import scope_error
from chaoscypher_core.services.workflows.tools.engine.handlers.template_lookup import (
    resolve_template,
)
from chaoscypher_core.utils.tool_failure import discard_failed_work, log_tool_failure


if TYPE_CHECKING:
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol
    from chaoscypher_core.ports.index import IndexingProtocol
    from chaoscypher_core.ports.search import SearchRepositoryProtocol
    from chaoscypher_core.settings import SearchSettings

logger = structlog.get_logger(__name__)

_NOT_YET_SEARCHABLE = " (saved; not yet searchable, indexing failed: do not repeat this call)"
"""Added to a write's message when the node committed but its indexing failed."""
_KEPT_PERSON_EDITS = (
    "Kept as a person set it: {}. A person changed this by hand, so this tool cannot. They can "
    "change it on the node's page in the web interface, or with 'chaoscypher graph node update'."
)
"""What an update says of the fields a person's edits kept (``resolution.person_edits``)."""
_DELETE_IS_A_PERSONS = (
    "Nothing was deleted. A person made or changed this node or one of its relationships by "
    "hand, so this tool cannot delete it. They can delete it themselves on the node's page in "
    "the web interface, or with 'chaoscypher graph node delete'."
)

_TEMPLATE_OVERFETCH = 10
"""How many times ``limit`` a template-filtered node search reads: the search cannot filter by template."""


def _text(node: Node) -> tuple[str, dict[str, Any]]:
    """What an update can change: the label and the properties."""
    return node.label, dict(node.properties or {})


class NodeToolHandlers:
    """Handles all node-related tool operations."""

    def __init__(
        self,
        graph_repository: GraphRepositoryProtocol,
        search_repository: SearchRepositoryProtocol,
        indexing_repository: IndexingProtocol | None = None,
        embedding_callback: Callable | None = None,
        search_settings: SearchSettings | None = None,
        embedding_provider: EmbeddingProviderProtocol | None = None,
    ) -> None:
        """Initialize the instance.

        Args:
            graph_repository: Repository for graph operations.
            search_repository: Repository for search operations.
            indexing_repository: Optional repository for chunk operations.
            embedding_callback: Async callback for generating embeddings.
            search_settings: Optional search settings for reranking configuration.
            embedding_provider: The provider that embeds a node written through the tools
                (``create_node``, ``update_node``); None indexes keywords alone.

        """
        self.graph = graph_repository
        self.search = search_repository
        self.indexing = indexing_repository
        self.embedding_callback = embedding_callback
        self.search_settings = search_settings
        self.embedding_provider = embedding_provider
        self._ranker: Any | None = None

    def _make_embedding_callback(
        self,
    ) -> Callable[[str], Coroutine[Any, Any, dict[str, Any]]] | None:
        """Return the injected embedding callback, or None if unavailable.

        Returns:
            Async callback that embeds text, or None if no callback provided.

        """
        return self.embedding_callback

    async def _get_ranker(self) -> Any | None:
        """Get or create the CrossEncoder instance (lazy singleton).

        Returns:
            CrossEncoder instance, or None if unavailable.

        """
        if self._ranker is not None:
            return self._ranker
        try:
            import asyncio

            from sentence_transformers import CrossEncoder

            from chaoscypher_core.utils.hub_kernels import disable_hub_kernels

            disable_hub_kernels()
            model_name = "Alibaba-NLP/gte-reranker-modernbert-base"
            if self.search_settings:
                model_name = self.search_settings.rerank_model_name
            # Model load can download weights / read from disk for seconds to
            # minutes — offload so the event loop is not blocked
            self._ranker = await asyncio.to_thread(CrossEncoder, model_name)
            logger.info("cross_encoder_ranker_initialized", model=model_name)
            return self._ranker
        except Exception:
            logger.warning("cross_encoder_unavailable", exc_info=True)
            return None

    async def _rerank_chunks(self, query: str, chunks: list[dict], limit: int) -> list[dict]:
        """Re-rank chunks using sentence-transformers CrossEncoder.

        Args:
            query: User's search query.
            chunks: Hydrated chunk dicts from hybrid search.
            limit: Final number of chunks to return.

        Returns:
            Re-ordered (and trimmed) chunk list, or original on failure.

        """
        ranker = await self._get_ranker()
        if not ranker or len(chunks) <= 1:
            return chunks[:limit]

        try:
            import asyncio

            # Build document list for CrossEncoder
            documents = [chunk.get("original_content", "") for chunk in chunks]

            # Run synchronous inference in thread to not block event loop
            results = await asyncio.to_thread(ranker.rank, query, documents, top_k=limit)

            # Reorder chunks by CrossEncoder score (results are sorted desc)
            reordered = []
            for result in results:
                idx = result["corpus_id"]
                if isinstance(idx, int) and 0 <= idx < len(chunks):
                    reordered.append(chunks[idx])

            logger.info(
                "rerank_completed",
                query_length=len(query),
                candidates=len(chunks),
                reranked=len(reordered),
                top_score=results[0].get("score") if results else None,
            )
            return reordered

        except Exception:
            logger.warning(
                "rerank_failed_using_original_order", query_length=len(query), exc_info=True
            )
            return chunks[:limit]

    async def search_nodes(
        self,
        query: str,
        limit: int = 10,
        template_ids: list[str] | None = None,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Search for nodes using hybrid search.

        Args:
            query: Text to search for
            limit: Maximum number of results (default 10)
            template_ids: Optional list of template IDs to filter results
                         (e.g., ["person", "character"] to find only people)
            source_ids: Optional list of source IDs to filter results

        Nodes only: ``search_chunks`` is the tool for document text.
        """
        # Nodes only and inside the scope, before the cut: document chunks and
        # other sources' nodes would take the result slots.
        node_ids = await self.search.hybrid_search(
            query,
            k=limit * _TEMPLATE_OVERFETCH if template_ids else limit,
            embedding_provider_callback=self._make_embedding_callback(),
            item_type="node",
            source_ids=source_ids or None,
        )

        # Fetch nodes
        node_id_list = [nid for nid, _ in node_ids]
        nodes = self.graph.get_nodes_batch(node_id_list, include_embedding=False)
        nodes_dict = {node.id: node for node in nodes}

        # Build template name lookup for filtering (if template_ids filter is used)
        template_name_map: dict[str, str] = {}  # template_id -> template_name
        if template_ids:
            # Get template info for all nodes to enable name-based filtering
            unique_template_ids = {node.template_id for node in nodes if node}
            for tid in unique_template_ids:
                try:
                    template = self.graph.get_template(tid)
                    if template:
                        # Handle both Pydantic model and dict returns
                        name = getattr(template, "name", None) or (
                            template.get("name", "") if isinstance(template, dict) else ""  # type: ignore[unreachable]
                        )
                        if name:
                            template_name_map[tid] = name
                except Exception:
                    logger.debug("template_lookup_failed", template_id=tid)

        # Build node results list with optional template filtering
        node_results: list[dict[str, Any]] = []
        filtered_count = 0
        for node_id, score in node_ids:
            if len(node_results) >= limit:
                break
            node = nodes_dict.get(node_id)
            if node:
                # Apply template_id filter if specified
                if template_ids:
                    # Check if node's template matches any in the filter list
                    # Support matching by: template ID, template name, or partial match
                    template_name = template_name_map.get(node.template_id, "").lower()
                    matches_filter = any(
                        tid.lower() in node.template_id.lower()
                        or node.template_id.lower() in tid.lower()
                        or tid.lower() in template_name
                        or template_name in tid.lower()
                        for tid in template_ids
                    )
                    if not matches_filter:
                        filtered_count += 1
                        continue

                # Filter by source scope
                if source_ids and not item_in_source_scope(node, frozenset(source_ids)):
                    filtered_count += 1
                    continue

                node_results.append(
                    {
                        "id": node.id,
                        "label": node.label,
                        "template_id": node.template_id,
                        "entity_type": getattr(node, "entity_type", None),
                        "properties": node.properties,
                        "score": score,
                    }
                )

        # Analyze result types for better feedback
        result_types: dict[str, int] = {}
        for node_result in node_results:
            template_id = node_result.get("template_id", "unknown")
            # Extract template name from ID (e.g., "template_xxx" or "person")
            if isinstance(template_id, str):
                template_name = template_id.split("_")[-1] if "_" in template_id else template_id
            else:
                template_name = "unknown"
            result_types[template_name] = result_types.get(template_name, 0) + 1

        # Check if results might not match expected entity type: a person is a node
        # of the core type Person (spec 2026-10-07 § 6), whatever its pack subtype
        # (character, author: ``properties.entity_subtype``); the template is the
        # core type's.
        has_person_results = any(
            r.get("entity_type") == "Person" or "person" in str(r.get("template_id", "")).lower()
            for r in node_results
        )

        # Generate hint if results seem like abstract concepts (only when not filtering)
        hint = None
        if node_results and not has_person_results and not template_ids:
            hint = (
                "Results appear to be abstract concepts. If searching for a person (a character, "
                "an author: a Person with that subtype), try search_nodes with "
                "template_ids=['person'], or use resolve_node(query) to find the canonical entity."
            )

        return {
            "success": True,
            "count": len(node_results),
            "nodes": node_results,
            "filtered_out": filtered_count if template_ids else 0,
            "query": query,
            "template_filter": template_ids,
            "result_types": result_types,
            "hint": hint,
        }

    @tool_handler("search_chunks_failed")
    async def search_chunks(
        self,
        query: str,
        limit: int = 5,
        source_id: str | None = None,
        source_ids: list[str] | None = None,
        tags: list[str] | None = None,
        match: str = "any",
    ) -> dict:
        """Search document chunks and return full content.

        Use for finding quotes, descriptions, or textual evidence in source documents.
        The scope (sources and tags) is applied inside the search, before its limit:
        a source outranked by others still answers.

        Args:
            query: Text to search for in document chunks
            limit: Maximum number of chunks to return (default 5)
            source_id: Optional single source ID to filter results
            source_ids: Optional list of source IDs to filter results; with
                ``source_id`` too, the scope is both (their intersection)
            tags: Optional document tags: only documents carrying them
            match: ``any`` (the default) or ``all`` of ``tags``

        Returns:
            Dict with success status and list of chunks with content; each
            chunk names its document's ``filename`` and ``source_title``
            (the title, else the filename)

        """
        if not self.indexing:
            return {
                "success": False,
                "error": "Chunk search not available (no indexing repository)",
            }
        try:
            tag_names, tag_match = filter_tag_scope(tags or [], match)
        except TagRuleError as exc:
            return {"success": False, "error": exc.message}
        scope = list(dict.fromkeys(source_ids or []))
        if source_id:
            scope = [source_id] if not source_ids or source_id in scope else []
            if not scope:  # the two name no common source: nothing to search
                return {"success": True, "count": 0, "chunks": [], "query": query}

        # Ensure minimum limit for LLM return count
        min_limit = self.search_settings.search_chunks_min_limit if self.search_settings else 5
        limit = max(limit, min_limit)

        # Determine whether reranking is active
        rerank_enabled = bool(self.search_settings and self.search_settings.enable_rerank)
        fetch_multiplier = (
            self.search_settings.rerank_candidate_multiplier
            if rerank_enabled and self.search_settings
            else 2
        )

        # Fetch enough candidates for reranking quality
        min_candidates = (
            self.search_settings.rerank_min_candidates
            if rerank_enabled and self.search_settings
            else 15
        )
        fetch_count = max(limit * fetch_multiplier, min_candidates)

        # Search with multiplied limit to get candidates for reranking
        # Use lower similarity threshold for RAG retrieval (default 0.55 is
        # too strict for many embedding models)
        search_results = await self.search.hybrid_search(
            query,
            k=fetch_count,
            embedding_provider_callback=self._make_embedding_callback(),
            min_similarity=0.3,
            item_type="chunk",
            source_ids=scope,
            tags=tag_names,
            tag_match=tag_match,
        )

        # Max chunks to collect before reranking trims to final limit
        max_chunks = fetch_count if rerank_enabled else limit

        # Filter to chunks only and hydrate content
        chunk_hits = [
            (result_id[6:], score)
            for result_id, score in search_results
            if result_id.startswith("chunk:")
        ]
        # One batch SELECT instead of one per hit; missing ids are silently
        # absent from the lookup map, matching the old per-id loop.
        chunks_by_id = {
            row["id"]: row
            for row in self.indexing.get_chunks_by_ids_batch([cid for cid, _ in chunk_hits])
        }

        chunks: list[dict] = []
        # The source filenames and titles for the citation labels, one read per database
        # for the hits (chunk_hydration); the search already applied the scope.
        hit_rows = [row for row in (chunks_by_id.get(cid) for cid, _ in chunk_hits) if row]
        source_filenames = chunk_source_filenames(
            hit_rows, getattr(self.indexing, "get_source_filenames_by_ids", None)
        )
        source_titles = chunk_source_titles(
            hit_rows, getattr(self.indexing, "get_source_titles_by_ids", None)
        )
        for chunk_uuid, score in chunk_hits:
            chunk_data = chunks_by_id.get(chunk_uuid)
            if chunk_data:
                original_content = chunk_data["content"]
                chunk_source_id = chunk_data.get("source_id", "")

                # Use short alias (C0, C1, ...) instead of UUID
                # for LLM readability — mapped back during enrichment
                chunk_id = chunk_data["id"]
                alias = f"C{len(chunks)}"
                filename = source_filenames.get(chunk_source_id, "")

                # Number sentences and build header via shared utility
                numbered_content, sentence_count = format_chunk_content(
                    original_content, filename, alias
                )

                # Strip combined_content from metadata before sending
                # to LLM — it contains sibling chunks' text which causes
                # the LLM to quote from chunks it didn't actually search for.
                chunk_meta = clean_chunk_metadata(chunk_data.get("chunk_metadata"))

                chunks.append(
                    {
                        "chunk_id": chunk_id,
                        "chunk_alias": alias,
                        "content": numbered_content,
                        "original_content": original_content,
                        "source_id": chunk_source_id,
                        "filename": filename,
                        "source_title": source_titles.get(chunk_source_id, ""),
                        "chunk_index": chunk_data.get("chunk_index"),
                        "page_number": chunk_data.get("page_number"),
                        "section": chunk_data.get("section"),
                        "start_time": chunk_data.get("start_time"),
                        "end_time": chunk_data.get("end_time"),
                        "sentence_count": sentence_count,
                        "chunk_metadata": chunk_meta,
                        "score": score,
                    }
                )
                if len(chunks) >= max_chunks:
                    break

        # Re-rank if enabled, then trim to requested limit
        if rerank_enabled and len(chunks) > 1:
            chunks = await self._rerank_chunks(query, chunks, limit)
            # Re-assign aliases after reranking (C0, C1, ...)
            assign_chunk_aliases(chunks)
        else:
            chunks = chunks[:limit]

        logger.info(
            "search_chunks_completed",
            query_length=len(query),
            chunks_found=len(chunks),
            source_filter=scope or None,
            tag_filter=tag_names or None,
            reranked=rerank_enabled,
        )

        return {
            "success": True,
            "count": len(chunks),
            "chunks": chunks,
            "query": query,
        }

    @tool_handler("get_node_failed")
    async def get_node(
        self,
        node_id: str | None = None,
        query: str | None = None,
        source_ids: list[str] | None = None,
        **kwargs: Any,
    ) -> dict:
        """Get node details.

        Args:
            node_id: Optional node ID to retrieve
            query: Optional search query to find the node first
            source_ids: Optional source scope filter
            **kwargs: Additional keyword arguments (unused)

        Returns:
            Dict with success status and node details

        """
        if not node_id and not query:
            return {"success": False, "error": "Either node_id or query must be provided"}

        # If query is provided, search for the node first
        if query and not node_id:
            logger.info("finding_node_via_query", query_length=len(query))
            search_results = self.search.keyword_search(query, limit=5)

            # Filter out chunk hits (mirrors resolve_node) — the top result can
            # be a chunk ID, which get_node can never resolve
            node_hits = [rid for rid, _score in search_results if not rid.startswith("chunk:")]
            if not node_hits:
                return {"success": False, "error": f"No nodes found matching query: {query}"}

            node_id = node_hits[0]
            logger.info("node_found_via_query", node_id=node_id, query_length=len(query))

        # At this point, node_id must be set (either passed in or from search)
        assert node_id is not None, "node_id must be set"

        # Get the node
        node = self.graph.get_node(node_id)
        if not node:
            return {"success": False, "error": f"Node not found: {node_id}"}

        denied = scope_error(node, source_ids)
        if denied:
            return {"success": False, "error": denied}

        # Convert datetime to ISO string for JSON serialization
        created_at = node.created_at.isoformat() if node.created_at else None
        updated_at = node.updated_at.isoformat() if node.updated_at else None

        return {
            "success": True,
            "node": {
                "id": node.id,
                "template_id": node.template_id,
                "label": node.label,
                "properties": node.properties,
                "source_id": node.source_id,
                "created_at": created_at,
                "updated_at": updated_at,
            },
            "search_query": query if query else None,
        }

    async def _index_written(self, node: Node) -> bool:
        """Index a node the tools wrote, the way the commit path indexes an extracted one.

        Keywords always; the vector too when a provider is wired (``reembed_nodes``, the one
        re-embed path, which also refreshes the search index's node row).

        Best effort, True when it indexed: the node is already committed, so a failure is
        logged by type and the write still answers success. "Not done … try again" made a
        retrying agent create a duplicate person-made node no identity pass merges.
        """
        try:
            self.search.index_node(node)
            if self.embedding_provider is not None:
                await reembed_nodes(
                    self.graph, [node.id], self.embedding_provider, search=self.search
                )
        except Exception as error:
            discard_failed_work(self.graph)
            log_tool_failure(
                logger, "tool_node_index_failed", error, level="warning", node_id=node.id
            )
            return False
        return True

    @tool_handler("list_nodes_failed")
    async def list_nodes(
        self,
        template_id: str | None = None,
        skip: int = 0,
        limit: int = 50,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Page the graph's nodes, every template's or one template's (by id or name)."""
        resolved: str | None = None
        if template_id is not None:
            found = resolve_template(self.graph, template_id, "node")
            if isinstance(found, dict):
                return found
            resolved = found
        nodes = self.graph.list_nodes(
            template_id=resolved,
            source_ids=source_ids,
            skip=skip,
            limit=limit,
            include_embedding=False,
        )
        return {
            "success": True,
            "count": len(nodes),
            "skip": skip,
            "limit": limit,
            "nodes": [
                {
                    "id": n.id,
                    "label": n.label,
                    "template_id": n.template_id,
                    "properties": n.properties,
                }
                for n in nodes
            ],
        }

    @tool_handler("create_node_failed")
    async def create_node(
        self,
        template_id: str,
        label: str,
        properties: dict[str, Any],
        source_ids: list[str] | None = None,
    ) -> dict:
        """Create a new node; ``template_id`` may be the template's name."""
        resolved = resolve_template(self.graph, template_id, "node", restore_shipped=True)
        if isinstance(resolved, dict):
            return resolved
        node = self.graph.create_node(
            NodeCreate(template_id=resolved, label=label, properties=properties),
            person_made=True,  # made by a person (or an agent for one), no source
        )
        indexed = await self._index_written(node)

        return {
            "success": True,
            "message": f"Created node: {label}" + ("" if indexed else _NOT_YET_SEARCHABLE),
            "node_id": node.id,
            "node": {
                "id": node.id,
                "label": node.label,
                "template_id": node.template_id,
                "properties": node.properties,
            },
            "indexed": indexed,
        }

    @tool_handler("update_node_failed")
    async def update_node(
        self,
        node_id: str,
        label: str | None = None,
        properties: dict[str, Any] | None = None,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Update a node: a new ``label``, and ``properties`` merged into those it has.

        A property the call does not name stays; one given as None is removed. A field a
        person changed stays as they set it, and the answer names it.
        """
        # One locked unit: a property another writer adds between the read and
        # the write would be lost.
        with self.graph.write_locked():
            existing = self.graph.get_node(node_id, include_embedding=False)
            if existing is None:
                return {"success": False, "error": f"Node not found: {node_id}"}
            denied = scope_error(existing, source_ids)
            if denied:
                return {"success": False, "error": denied}

            update_data: dict[str, Any] = {}
            if label is not None:
                update_data["label"] = label
            if properties is not None:
                merged = {**(existing.properties or {}), **properties}
                update_data["properties"] = {
                    key: value
                    for key, value in merged.items()
                    if not (key in properties and value is None)
                }
            node = self.graph.update_node(node_id, NodeUpdate(**update_data))
        if node is None:
            return {"success": False, "error": f"Failed to update node: {node_id}"}
        kept = refused(self.graph.node_person_edits(node_id), (label, properties))
        if kept and _text(node) == _text(existing):
            return {
                "success": False,
                "error": "Nothing was changed. " + _KEPT_PERSON_EDITS.format(", ".join(kept)),
                "kept_person_edits": kept,
            }
        indexed = await self._index_written(node)

        answer: dict[str, Any] = {
            "success": True,
            "message": f"Updated node: {node.label}" + ("" if indexed else _NOT_YET_SEARCHABLE),
            "node_id": node.id,
            "indexed": indexed,
        }
        if kept:
            answer["message"] += ". " + _KEPT_PERSON_EDITS.format(", ".join(kept))
            answer["kept_person_edits"] = kept
        return answer

    @tool_handler("delete_node_failed")
    async def delete_node(self, node_id: str, source_ids: list[str] | None = None) -> dict:
        """Delete a node, unless a person typed in or changed it or a relationship of its."""
        # Validate scope before deleting
        if source_ids:
            existing = self.graph.get_node(node_id)
            if existing:
                denied = scope_error(existing, source_ids)
                if denied:
                    return {"success": False, "error": denied}

        with self.graph.write_locked():  # no person's edit lands between the check and the delete
            if self.graph.deleting_takes_person_edits(node_id):
                return {
                    "success": False,
                    "error": _DELETE_IS_A_PERSONS,
                    "code": "PERSON_EDITED",
                }
            success = delete_node(self.graph, node_id)
        if success:
            # Out of the search indexes too, as NodeService.delete_node does: a
            # deleted node left there stays the top hit, and get_node(query=...)
            # and resolve_node then answer "not found". Best effort, like
            # _index_written — the node is already gone.
            try:
                self.search.delete_node(node_id)
            except Exception as error:
                discard_failed_work(self.graph)
                log_tool_failure(
                    logger, "tool_node_deindex_failed", error, level="warning", node_id=node_id
                )
            return {"success": True, "message": f"Deleted node: {node_id}"}
        return {"success": False, "error": "Failed to delete node"}

    @tool_handler("get_node_context_failed")
    async def get_node_context(
        self,
        node_id: str,
        include_edges: bool = True,
        include_chunks: bool = False,
        edge_limit: int = 20,
        chunk_limit: int = 5,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Get comprehensive context for a node including edges, related nodes, and chunks.

        Args:
            node_id: The ID of the node to get context for
            include_edges: Whether to include edge information (default True)
            include_chunks: Whether to include document chunks mentioning this node
            edge_limit: Maximum edges to include (default 20)
            chunk_limit: Maximum chunks to include (default 5)
            source_ids: Optional source scope filter

        Returns:
            Dict with node details, edges, related nodes, and optionally chunks

        """
        # Get the main node
        node = self.graph.get_node(node_id)
        if not node:
            return {"success": False, "error": f"Node not found: {node_id}"}

        denied = scope_error(node, source_ids)
        if denied:
            return {"success": False, "error": denied}

        # Convert datetime to ISO string for JSON serialization
        created_at = node.created_at.isoformat() if node.created_at else None
        updated_at = node.updated_at.isoformat() if node.updated_at else None

        result = {
            "success": True,
            "node": {
                "id": node.id,
                "label": node.label,
                "template_id": node.template_id,
                "properties": node.properties,
                "source_id": node.source_id,
                "created_at": created_at,
                "updated_at": updated_at,
            },
        }

        if include_edges:
            # Get edges connected to this node using proper filters
            # (fetching all edges and filtering locally doesn't scale)
            scope = source_ids or None
            outgoing_edges = self.graph.list_edges(
                source_node_id=node_id, scope_source_ids=scope, limit=edge_limit
            )
            incoming_edges = self.graph.list_edges(
                target_node_id=node_id, scope_source_ids=scope, limit=edge_limit
            )

            # Collect related node IDs
            related_node_ids: set[str] = set()
            for edge in outgoing_edges:
                related_node_ids.add(edge.target_node_id)
            for edge in incoming_edges:
                related_node_ids.add(edge.source_node_id)

            # Batch fetch related nodes
            related_nodes = self.graph.get_nodes_batch(
                list(related_node_ids), include_embedding=False
            )
            nodes_dict = {n.id: n for n in related_nodes}

            # Build edge summaries
            result["outgoing_edges"] = [
                {
                    "edge_id": e.id,
                    "label": e.label,
                    "template_id": e.template_id,
                    "target": {
                        "id": e.target_node_id,
                        "label": nodes_dict[e.target_node_id].label
                        if e.target_node_id in nodes_dict
                        else "[unknown]",
                    },
                }
                for e in outgoing_edges
            ]

            result["incoming_edges"] = [
                {
                    "edge_id": e.id,
                    "label": e.label,
                    "template_id": e.template_id,
                    "source": {
                        "id": e.source_node_id,
                        "label": nodes_dict[e.source_node_id].label
                        if e.source_node_id in nodes_dict
                        else "[unknown]",
                    },
                }
                for e in incoming_edges
            ]

            result["edge_summary"] = {
                "outgoing_count": len(outgoing_edges),
                "incoming_count": len(incoming_edges),
                "total_related_nodes": len(related_node_ids),
            }

        # Include document chunks mentioning this node
        if include_chunks and self.indexing:
            chunk_results = await self.search_chunks(
                node.label, limit=chunk_limit, source_ids=source_ids
            )
            if chunk_results.get("success"):
                related_chunks = chunk_results.get("chunks", [])
                result["related_chunks"] = related_chunks
                result["chunks_count"] = len(related_chunks)

        return result

    @tool_handler("resolve_node_failed")
    async def resolve_node(
        self,
        query: str,
        include_alternatives: bool = True,
        max_alternatives: int = 3,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Resolve an alias, nickname, or description to a canonical node.

        Use this when the user refers to an entity by a nickname, title, or
        descriptive phrase (e.g., "The Little Princess", "Natasha's suitor").

        Strategy:
        1. First try keyword search (with label boosting) - best for exact name matches
        2. If keyword search finds good matches, use those
        3. Fall back to hybrid/semantic search for descriptive queries

        Args:
            query: The alias, nickname, or description to resolve
            include_alternatives: Whether to include alternative matches (default True)
            max_alternatives: Maximum alternative matches to return (default 3)
            source_ids: Optional source scope filter

        Returns:
            Dict with the best matching node and confidence score

        """
        search_limit = max_alternatives + 2 if include_alternatives else 2
        search_method = "keyword"

        # Strategy 1: Try keyword search first (has label boosting)
        # This works best for exact or partial name matches like "Pierre" -> "Pierre Bezukhov"
        # Both searches read nodes only, inside the scope, before their limit.
        scope = source_ids or None
        node_results = self.search.keyword_search(
            query, limit=search_limit, item_type="node", source_ids=scope
        )

        # If keyword search didn't find good results, try hybrid/semantic search
        # (semantic search is better for descriptive queries like "Napoleon's enemy")
        if not node_results or (node_results and node_results[0][1] < 1.0):
            hybrid_node_results = await self.search.hybrid_search(
                query,
                k=search_limit,
                embedding_provider_callback=self._make_embedding_callback(),
                item_type="node",
                source_ids=scope,
            )

            # Use hybrid results if they're better than keyword results
            if hybrid_node_results and (
                not node_results or hybrid_node_results[0][1] > node_results[0][1]
            ):
                node_results = hybrid_node_results
                search_method = "hybrid"

        # Filter by source scope
        if source_ids and node_results:
            filtered = []
            for rid, score in node_results:
                n = self.graph.get_node(rid)
                if n and not scope_error(n, source_ids):
                    filtered.append((rid, score))
            node_results = filtered

        if not node_results:
            return {
                "success": False,
                "error": f"Could not resolve '{query}' to any node",
                "query": query,
            }

        # Get the best match
        best_id, best_score = node_results[0]
        best_node = self.graph.get_node(best_id)

        if not best_node:
            return {"success": False, "error": f"Node {best_id} not found"}

        # Extract aliases from properties if they exist
        aliases: list[str] = []
        if best_node.properties:
            # Check common alias property names
            for alias_key in ["aliases", "nicknames", "also_known_as", "titles"]:
                alias_val = best_node.properties.get(alias_key)
                if isinstance(alias_val, list):
                    aliases.extend(alias_val)
                elif isinstance(alias_val, str) and alias_val:
                    aliases.append(alias_val)

        result: dict = {
            "success": True,
            "query": query,
            "resolved_node": {
                "id": best_node.id,
                "label": best_node.label,
                "template_id": best_node.template_id,
                "properties": best_node.properties,
            },
            "confidence": best_score,
            "search_method": search_method,
            "aliases": aliases,
        }

        # Include alternatives if requested
        if include_alternatives and len(node_results) > 1:
            alt_ids = [rid for rid, _ in node_results[1 : max_alternatives + 1]]
            alt_nodes = self.graph.get_nodes_batch(alt_ids, include_embedding=False)
            alt_dict = {n.id: n for n in alt_nodes}

            result["alternatives"] = [
                {
                    "id": rid,
                    "label": alt_dict[rid].label if rid in alt_dict else "[unknown]",
                    "confidence": score,
                }
                for rid, score in node_results[1 : max_alternatives + 1]
                if rid in alt_dict
            ]

        return result
