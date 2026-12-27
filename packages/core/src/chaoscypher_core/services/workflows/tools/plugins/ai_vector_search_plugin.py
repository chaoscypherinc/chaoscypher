# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Vector Search Plugin - Semantic/Hybrid Search.

Performs semantic search using vector embeddings with hybrid fallback.
Filters results by template; matches by meaning need the similarity threshold.

Extracted from executors/vector_operations.py and converted to plugin architecture.
"""

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import OperationError


if TYPE_CHECKING:
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol
    from chaoscypher_core.services.workflows.tools.plugins import ToolExecutionContext

logger = structlog.get_logger(__name__)

_TEMPLATE_OVERFETCH = 10


def _embedding_provider(context: ToolExecutionContext) -> EmbeddingProviderProtocol | None:
    """What embeds the query, or None (keywords alone) when vector search is off."""
    if context.embedding_provider is not None:
        return context.embedding_provider
    if context.build_embedding_provider is None or context.settings is None:
        return None
    return context.build_embedding_provider(context.settings)


class SearchPlugin:
    """Vector Search tool plugin.

    Execute AI-powered semantic/hybrid search using embeddings. Combines
    vector similarity with keyword fallback for robust results.
    """

    @property
    def tool_id(self) -> str:
        """Stub implementation - not yet implemented."""
        return "ai.vector_search"

    @property
    def category(self) -> str:
        """Stub implementation - not yet implemented."""
        return "ai"

    @property
    def icon(self) -> str:
        """MUI icon name for UI display."""
        return "TravelExplore"

    @property
    def name(self) -> str:
        """Stub implementation - not yet implemented."""
        return "Vector Search"

    @property
    def description(self) -> str:
        """Stub implementation - not yet implemented."""
        return "Semantic search using vector embeddings with hybrid fallback"

    @property
    def input_schema(self) -> dict[str, Any]:
        """Stub implementation - not yet implemented."""
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query text"},
                "template_id": {"type": "string", "description": "Filter by template ID"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Maximum results to return",
                    "default": 10,
                },
                "threshold": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 1.0,
                    "description": "Minimum similarity of a match by meaning (keyword matches always count)",
                    "default": 0.7,
                },
            },
            "required": ["query"],
        }

    @property
    def output_schema(self) -> dict[str, Any]:
        """Output schema for Vector Search tool."""
        return {
            "type": "object",
            "properties": {
                "nodes": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Matching nodes sorted by similarity, without their vectors",
                },
                "similarities": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Similarity scores for each node (0-1)",
                },
            },
            "required": ["nodes", "similarities"],
        }

    async def execute(
        self, inputs: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        """Execute semantic/hybrid search.

        Args:
            inputs: Tool inputs (query, template_id, limit, threshold)
            context: Execution context with graph manager

        Returns:
            Dictionary with matching nodes and similarity scores

        Raises:
            OperationError: If no search repository is available

        """
        query = inputs["query"]
        template_id = inputs.get("template_id")
        limit = inputs.get("limit", 10)
        threshold = inputs.get("threshold", 0.7)

        search = context.search_repository
        if search is None:
            raise OperationError(
                "Search repository not available",
                operation="ai.vector_search",
            )

        # Nodes only, so chunks never take their slots. The template is no
        # filter of the search: read further when one is asked for.
        provider = _embedding_provider(context)
        search_results = await search.hybrid_search(
            query,
            k=limit * _TEMPLATE_OVERFETCH if template_id else limit,
            embedding_provider_callback=provider.embed if provider is not None else None,
            min_similarity=threshold,
            item_type="node",
        )

        # Fetch nodes and apply filters. Their vectors stay out of the answer: it
        # is stored with the run, and a later step may put it into a prompt.
        node_ids = [node_id for node_id, _ in search_results]
        nodes_list = context.graph_manager.get_nodes_batch(node_ids, include_embedding=False)
        nodes_dict = {n.id: n for n in nodes_list}

        results = []
        for node_id, score in search_results:
            node = nodes_dict.get(node_id)
            if not node:
                continue

            # Filter by template if specified
            if template_id and node.template_id != template_id:
                continue

            results.append({"node": node.model_dump(mode="json"), "similarity": score})

            # Stop once we have enough results
            if len(results) >= limit:
                break

        return {
            "nodes": [r["node"] for r in results],
            "similarities": [r["similarity"] for r in results],
        }


__all__ = ["SearchPlugin"]
