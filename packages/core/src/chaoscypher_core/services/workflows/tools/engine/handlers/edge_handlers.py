# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Edge Tool Handlers.

Handles edge creation and listing operations.

Extracted from tool_executor.py for SRP compliance.
"""

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.models import EdgeCreate, EdgeDirection
from chaoscypher_core.services.workflows.tools.engine.handlers.decorators import tool_handler
from chaoscypher_core.services.workflows.tools.engine.handlers.source_scope import (
    named_node_scope_error,
    scope_error,
)
from chaoscypher_core.services.workflows.tools.engine.handlers.template_lookup import (
    resolve_template,
)
from chaoscypher_core.settings import GraphSettings


if TYPE_CHECKING:
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol

logger = structlog.get_logger(__name__)

# Load graph settings for default template IDs and relationship type
_GRAPH = GraphSettings()
_DEFAULT_EDGE_TEMPLATE = _GRAPH.default_edge_template
_DEFAULT_RELATIONSHIP_TYPE = _GRAPH.default_relationship_type


class EdgeToolHandlers:
    """Handles all edge-related tool operations."""

    def __init__(self, graph_repository: GraphRepositoryProtocol):
        """Initialize the instance.

        Args:
            graph_repository: Repository for graph operations.

        """
        self.graph = graph_repository

    @tool_handler("create_edge_failed")
    async def create_edge(
        self,
        source_node_id: str,
        target_node_id: str,
        template_id: str = _DEFAULT_EDGE_TEMPLATE,
        label: str = _DEFAULT_RELATIONSHIP_TYPE,
        properties: dict[str, Any] | None = None,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Create an edge between nodes; ``template_id`` may be the template's name.

        The template is checked, and a shipped one the database lost restored, and both
        nodes are checked (that they exist, and are in the source scope), before the insert: an answer the client can act on, never a
        foreign-key failure.
        """
        if properties is None:
            properties = {}
        resolved = resolve_template(self.graph, template_id, "edge", restore_shipped=True)
        if isinstance(resolved, dict):
            return resolved
        for node_id in (source_node_id, target_node_id):
            node = self.graph.get_node(node_id, include_embedding=False)
            if node is not None and (denied := scope_error(node, source_ids)):
                return {"success": False, "error": denied}
            if node is None:
                return {
                    "success": False,
                    "error": f"Unknown node: {node_id}",
                    "code": "UNKNOWN_NODE",
                }

        edge = self.graph.create_edge(
            EdgeCreate(
                source_node_id=source_node_id,
                target_node_id=target_node_id,
                template_id=resolved,
                label=label,
                properties=properties,
            ),
            person_made=True,  # made by a person (or an agent for one), no source
        )

        return {
            "success": True,
            "message": f"Created edge: {label}",
            "edge_id": edge.id,
            "edge": {
                "id": edge.id,
                "source_node_id": edge.source_node_id,
                "target_node_id": edge.target_node_id,
                "label": edge.label,
                "properties": edge.properties,
            },
        }

    @tool_handler("list_edges_failed")
    async def list_edges(
        self,
        node_id: str | None = None,
        limit: int = 100,
        source_ids: list[str] | None = None,
    ) -> dict:
        """List edges, optionally filtered by node and source scope."""
        edges = self.graph.list_edges(
            node_id=node_id, scope_source_ids=source_ids or None, limit=limit
        )

        return {
            "success": True,
            "count": len(edges),
            "edges": [
                {
                    "id": edge.id,
                    "source_node_id": edge.source_node_id,
                    "target_node_id": edge.target_node_id,
                    "label": edge.label,
                    "template_id": edge.template_id,
                    "properties": edge.properties,
                }
                for edge in edges
            ],
        }

    @tool_handler("get_node_edges_failed")
    async def get_node_edges(
        self,
        node_id: str,
        direction: EdgeDirection = "both",
        edge_type: str | None = None,
        limit: int = 50,
        source_ids: list[str] | None = None,
    ) -> dict:
        """Get all edges connected to a node with direction and type filtering.

        Args:
            node_id: The ID of the node to get edges for
            direction: Edge direction - "outgoing", "incoming", or "both"
            edge_type: Filter by edge label or template_id (optional)
            limit: Maximum edges to return (default 50)
            source_ids: Optional source scope filter

        Returns:
            Dict with edges and connected node details

        """
        denied = named_node_scope_error(self.graph, node_id, source_ids)
        if denied:
            return {"success": False, "error": denied}

        # The type and the scope filter before the limit: a hub's first edges
        # may be of another type, or lead out of the scope.
        edges = self.graph.list_edges(
            source_node_id=node_id if direction == "outgoing" else None,
            target_node_id=node_id if direction == "incoming" else None,
            node_id=node_id if direction == "both" else None,
            edge_types=[edge_type] if edge_type else None,
            scope_source_ids=source_ids or None,
            limit=limit,
        )

        related = {
            edge.target_node_id if edge.source_node_id == node_id else edge.source_node_id
            for edge in edges
        }
        nodes_dict = {
            node.id: node
            for node in self.graph.get_nodes_batch(list(related), include_embedding=False)
        }

        # Build result with node details
        edges_with_nodes = []
        for edge in edges:
            is_outgoing = edge.source_node_id == node_id
            related_node_id = edge.target_node_id if is_outgoing else edge.source_node_id
            related_node = nodes_dict.get(related_node_id)

            edges_with_nodes.append(
                {
                    "edge_id": edge.id,
                    "label": edge.label,
                    "template_id": edge.template_id,
                    "direction": "outgoing" if is_outgoing else "incoming",
                    "related_node": {
                        "id": related_node.id,
                        "label": related_node.label,
                        "template_id": related_node.template_id,
                        "properties": related_node.properties,
                    }
                    if related_node
                    else {"id": related_node_id, "label": "[not found]"},
                    "properties": edge.properties,
                }
            )

        return {
            "success": True,
            "node_id": node_id,
            "direction": direction,
            "edge_type_filter": edge_type,
            "count": len(edges_with_nodes),
            "edges": edges_with_nodes,
        }
