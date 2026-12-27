# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Analytics Tool Handlers.

Handles graph analytics operations including structure analysis, pathfinding,
and similarity search.

Extracted from tool_executor.py for SRP compliance.
"""

import asyncio
from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.ports.search import item_in_source_scope
from chaoscypher_core.services.graph.engine.analytics import GraphAnalyticsService
from chaoscypher_core.services.workflows.tools.engine.handlers.decorators import tool_handler
from chaoscypher_core.services.workflows.tools.engine.handlers.source_scope import scope_error
from chaoscypher_core.settings import BatchingSettings


if TYPE_CHECKING:
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol
    from chaoscypher_core.ports.search import SearchRepositoryProtocol
    from chaoscypher_core.settings import EngineSettings

logger = structlog.get_logger(__name__)


def _template_matches(template_id: str, name: str, wanted: list[str]) -> bool:
    """Whether a template is one of ``wanted``: ids or names, any case, a part is enough."""
    keys = [key for key in (template_id.lower(), name.lower()) if key]
    return any(w in key or key in w for w in map(str.lower, wanted) for key in keys)


class AnalyticsToolHandlers:
    """Handles all graph analytics tool operations."""

    def __init__(
        self,
        graph_repository: GraphRepositoryProtocol,
        search_repository: SearchRepositoryProtocol,
        analytics_service: GraphAnalyticsService,
        node_limit: int | None = None,
        edge_limit: int | None = None,
        settings: EngineSettings | None = None,
    ):
        """Initialize the instance.

        Args:
            graph_repository: Repository for graph operations.
            search_repository: Repository for search operations.
            analytics_service: Service for graph analytics operations.
            node_limit: Max nodes to load for analytics.
            edge_limit: Max edges to load for analytics.
            settings: Optional engine settings with batching configuration.

        """
        if node_limit is None:
            _batching = settings.batching if settings else BatchingSettings()
            node_limit = _batching.graph_analysis_node_limit
        if edge_limit is None:
            _batching = settings.batching if settings else BatchingSettings()
            edge_limit = _batching.graph_analysis_edge_limit
        self.graph = graph_repository
        self.search = search_repository
        self.analytics = analytics_service
        self._node_limit = node_limit
        self._edge_limit = edge_limit

    async def _on_own_session[T](self, work: Callable[[GraphRepositoryProtocol], T]) -> T:
        """Run ``work`` on a thread, over a repository with a session of its own.

        Loading and analysing the whole graph takes seconds on a large one: on
        the event loop, every other request waits for it.
        """

        def run() -> T:
            """The thread's side: its session opens and closes here."""
            with self.graph.own_session() as graph:
                return work(graph)

        return await asyncio.to_thread(run)

    def _load_graph(
        self,
        graph: GraphRepositoryProtocol,
        *,
        source_ids: list[str] | None = None,
        template_ids: list[str] | None = None,
    ) -> tuple[list[Any], list[Any]]:
        """The nodes of a scope, up to the node limit, and the edges between them.

        The scope is read in SQL, before the limits: dropping rows from a full
        listing afterwards loses the scope's own rows past the limit.

        Args:
            graph: The repository to read from.
            source_ids: Only nodes these sources attest, or no source does.
            template_ids: Only nodes of these templates, by id or name
                (:func:`_template_matches`).

        Returns:
            ``(nodes, edges)``; minimal rows when the repository has them.
        """
        source_ids = source_ids or None
        templates: list[str] | None = None
        if template_ids:
            templates = [
                t.id
                for t in graph.list_templates(template_type="node", include_disabled_sources=True)
                if _template_matches(t.id, t.name, template_ids)
            ]
            if not templates:
                return [], []

        nodes: list[Any]
        edges: list[Any]
        if hasattr(graph, "list_nodes_minimal") and hasattr(graph, "list_edges_minimal"):
            nodes = graph.list_nodes_minimal(
                limit=self._node_limit, source_ids=source_ids, template_ids=templates
            )
            edges = graph.list_edges_minimal(
                limit=self._edge_limit, source_ids=source_ids, node_template_ids=templates
            )
        else:
            nodes = graph.list_nodes(limit=self._node_limit, minimal=True)
            edges = graph.list_edges(limit=self._edge_limit, minimal=True)

        # Again here, for a repository that does not take the scope
        if source_ids:
            scope = frozenset(source_ids)
            nodes = [n for n in nodes if item_in_source_scope(n, scope)]
        if templates is not None:
            nodes = [n for n in nodes if n.template_id in templates]
        node_ids = {n.id for n in nodes}
        edges = [e for e in edges if e.source_node_id in node_ids and e.target_node_id in node_ids]
        return nodes, edges

    def _incident_edges(
        self, node_id: str, edge_types: list[str] | None, source_ids: list[str] | None = None
    ) -> tuple[list[Any], list[Any]]:
        """Fetch a node's outgoing and incoming edges via indexed lookups.

        Args:
            node_id: Node whose incident edges to fetch.
            edge_types: Optional edge labels/template IDs to keep.
            source_ids: Optional source scope both ends of an edge must be in.

        Returns:
            ``(outgoing, incoming)`` edge lists.

        """
        filters: dict[str, Any] = {
            "edge_types": edge_types or None,
            "scope_source_ids": source_ids or None,
            "limit": self._edge_limit,
            "minimal": True,
        }
        outgoing = self.graph.list_edges(source_node_id=node_id, **filters)
        incoming = self.graph.list_edges(target_node_id=node_id, **filters)
        return list(outgoing), list(incoming)

    @tool_handler("graph_analysis_failed")
    async def analyze_graph_structure(
        self,
        template_ids: list[str] | None = None,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Analyze overall graph structure, optionally filtered by template types.

        Args:
            template_ids: Optional list of template IDs to filter analysis.
                         When provided, only nodes matching these templates
                         and edges between them are included in the analysis.
            source_ids: Optional source scope filter.

        Returns:
            Dict with graph statistics, communities, and top nodes by PageRank.

        """
        return await self._on_own_session(
            lambda graph: self._structure_of(graph, template_ids, source_ids)
        )

    def _structure_of(
        self,
        graph: GraphRepositoryProtocol,
        template_ids: list[str] | None,
        source_ids: list[str] | None,
    ) -> dict[str, Any]:
        """What ``analyze_graph_structure`` answers, read from ``graph``."""
        nodes, edges = self._load_graph(graph, source_ids=source_ids, template_ids=template_ids)

        # Basic statistics
        node_count = len(nodes)
        edge_count = len(edges)

        # Community detection
        communities = self.analytics.detect_communities(nodes, edges)

        # PageRank
        pagerank = self.analytics.calculate_pagerank(nodes, edges)

        # Clustering coefficient
        clustering = self.analytics.calculate_clustering_coefficient(nodes, edges)

        # Degree distribution
        degrees = GraphAnalyticsService.calculate_node_degrees_simple(edges)

        # Isolated nodes
        isolated = GraphAnalyticsService.find_isolated_nodes_simple(nodes, edges)

        # Limit community output to prevent massive responses for large graphs
        # Only include summary stats and sample members from top communities
        sorted_communities = sorted(
            communities["communities"],
            key=lambda c: c["size"],
            reverse=True,
        )
        community_summaries = [
            {
                "id": comm["id"],
                "size": comm["size"],
                "sample_members": comm["members"][:5],  # Only first 5 members
            }
            for comm in sorted_communities[:10]  # Top 10 communities by size
        ]

        result = {
            "success": True,
            "statistics": {
                "node_count": node_count,
                "edge_count": edge_count,
                "average_degree": sum(degrees.values()) / node_count if node_count else 0,
                "isolated_nodes": len(isolated),
                "num_communities": communities["num_communities"],
                "average_clustering": clustering["average_clustering"],
            },
            "communities": community_summaries,
            "top_nodes": pagerank["top_nodes"][:10],
            "isolated_nodes": isolated[:20],
        }

        # Add filter info if templates were specified
        if template_ids:
            result["template_filter"] = template_ids

        return result

    @tool_handler("find_shortest_path_failed")
    async def find_shortest_path(
        self,
        source_id: str,
        target_id: str,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Find shortest path between two nodes.

        Args:
            source_id: Starting node ID.
            target_id: Target node ID.
            source_ids: Optional source scope filter.

        Returns:
            Dict with shortest path results.

        """

        def work(graph: GraphRepositoryProtocol) -> dict[str, Any]:
            """Load the scope and search it."""
            nodes, edges = self._load_graph(graph, source_ids=source_ids)
            return self.analytics.find_shortest_path(nodes, edges, source_id, target_id)

        return await self._on_own_session(work)

    @tool_handler("find_similar_nodes_failed")
    async def find_similar_nodes(
        self,
        node_id: str,
        limit: int = 10,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Find nodes similar to the given node.

        Args:
            node_id: ID of the node to find similar nodes for.
            limit: Maximum number of similar nodes to return.
            source_ids: Optional source scope filter.

        Returns:
            Dict with similar nodes and similarity scores.

        """
        # Get the source node
        node = self.graph.get_node(node_id)
        if not node:
            return {"success": False, "error": f"Node not found: {node_id}"}

        # Check scope on the source node itself
        denied = scope_error(node, source_ids)
        if denied:
            return {"success": False, "error": denied}

        # Use vector search if node has embedding
        if node.embedding:
            # Nodes only, inside the scope: an unfiltered search also returns
            # document chunks, which take the result slots and then vanish at
            # hydration (20 near chunks and limit=3 answered nothing).
            results_list = self.search.vector_search(
                query_embedding=node.embedding,
                k=limit + 1,  # +1 to exclude self
                item_type="node",
                source_ids=source_ids,
            )

            # Remove the source node from results
            results = [(nid, score) for nid, score in results_list if nid != node_id][:limit]

            # Fetch nodes
            node_ids = [nid for nid, _ in results]
            nodes = self.graph.get_nodes_batch(node_ids, include_embedding=False)

            # Filter by source scope
            if source_ids:
                scope = frozenset(source_ids)
                nodes = [n for n in nodes if item_in_source_scope(n, scope)]
            nodes_dict = {n.id: n for n in nodes}

            similar = [
                {
                    "id": nid,
                    "label": nodes_dict[nid].label,
                    "similarity": score,
                    "template_id": nodes_dict[nid].template_id,
                }
                for nid, score in results
                if nid in nodes_dict
            ]
        else:
            # Fallback: nodes of the same template. The minimal listing filters
            # template and scope in SQL before its limit (+1 for the node
            # itself), so a call reads ~limit rows, not the whole node table.
            if hasattr(self.graph, "list_nodes_minimal"):
                all_nodes = list(
                    self.graph.list_nodes_minimal(
                        limit=limit + 1,
                        source_ids=source_ids or None,
                        template_ids=[node.template_id],
                    )
                )
            else:
                all_nodes = list(
                    self.graph.list_nodes(
                        template_id=node.template_id, limit=self._node_limit, minimal=True
                    )
                )
                if source_ids:
                    scope = frozenset(source_ids)
                    all_nodes = [n for n in all_nodes if item_in_source_scope(n, scope)]

            similar = [
                {
                    "id": n.id,
                    "label": n.label,
                    "similarity": 0.5,  # Arbitrary similarity for same template
                    "template_id": n.template_id,
                }
                for n in all_nodes
                if n.template_id == node.template_id and n.id != node_id
            ][:limit]

        return {
            "success": True,
            "count": len(similar),
            "similar_nodes": similar,
            "source_node": {"id": node.id, "label": node.label},
        }

    @tool_handler("traverse_path_failed")
    async def traverse_path(
        self,
        start_node_id: str,
        edge_types: list[str] | None = None,
        max_depth: int = 2,
        limit: int = 50,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Traverse the graph from a starting node following specified edge types.

        Use this for multi-hop queries like "children of X", "spouse's siblings", etc.

        Args:
            start_node_id: The ID of the node to start traversal from
            edge_types: List of edge labels/templates to follow (e.g., ["spouse_of", "sibling_of"])
                       If None, follows all edge types
            max_depth: Maximum depth of traversal (default 2)
            limit: Maximum total nodes to return (default 50)
            source_ids: Optional source scope filter

        Returns:
            Dict with traversal results including paths

        """
        # Get the starting node
        start_node = self.graph.get_node(start_node_id)
        if not start_node:
            return {"success": False, "error": f"Start node not found: {start_node_id}"}

        denied = scope_error(start_node, source_ids)
        if denied:
            return {"success": False, "error": denied}

        # Breadth first, up to `limit` nodes. A scoped walk only follows edges
        # between nodes of the scope: past a node outside it, the path would
        # name that node.
        visited: set[str] = {start_node_id}
        results: list[dict[str, Any]] = []
        queue: deque[tuple[str, list[dict[str, str]]]] = deque([(start_node_id, [])])

        while queue and len(results) < limit:
            current_id, path = queue.popleft()
            if len(path) >= max_depth:
                continue

            # Indexed per-node lookups: cost scales with the frontier, not
            # with the whole edge table.
            outgoing, incoming = self._incident_edges(current_id, edge_types, source_ids)
            steps = [(e.target_node_id, e.label, "outgoing") for e in outgoing]
            steps += [(e.source_node_id, e.label, "incoming") for e in incoming]
            for reached_id, label, direction in steps:
                if len(results) >= limit:
                    break
                if reached_id in visited:
                    continue
                visited.add(reached_id)
                step = {
                    "from": current_id,
                    "edge": label,
                    "to": reached_id,
                    "direction": direction,
                }
                reached_path = [*path, step]
                results.append(
                    {"node_id": reached_id, "path": reached_path, "depth": len(reached_path)}
                )
                queue.append((reached_id, reached_path))

        # Hydrate nodes
        nodes = self.graph.get_nodes_batch([r["node_id"] for r in results], include_embedding=False)
        nodes_dict = {n.id: n for n in nodes}

        # Build final results
        traversal_results = []
        for r in results:
            node = nodes_dict.get(r["node_id"])
            if node:
                traversal_results.append(
                    {
                        "node": {
                            "id": node.id,
                            "label": node.label,
                            "template_id": node.template_id,
                        },
                        "path": r["path"],
                        "depth": r["depth"],
                    }
                )

        return {
            "success": True,
            "start_node": {"id": start_node.id, "label": start_node.label},
            "edge_types_filter": edge_types,
            "max_depth": max_depth,
            "nodes_found": len(traversal_results),
            "results": traversal_results,
        }
