# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Edge Service for chaoscypher-engine.

Business logic for edge operations - thin wrapper around GraphRepository.
"""

from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import NotFoundError, ValidationError
from chaoscypher_core.models import EdgeWithNodes
from chaoscypher_core.services.graph.memory.supersession import delete_edge
from chaoscypher_core.utils.pagination import page_info


if TYPE_CHECKING:
    from chaoscypher_core.models import Edge, EdgeCreate, EdgeUpdate, Node
    from chaoscypher_core.ports.graph import EdgeSort, GraphRepositoryProtocol

logger = structlog.get_logger(__name__)


def _endpoint(node: Node | None) -> dict[str, str] | None:
    """What a list of edges shows of one end: its id, label and template."""
    if node is None:
        return None
    return {"id": node.id, "label": node.label, "template_id": node.template_id}


def _edge_row(edge: Edge, *, minimal: bool = False) -> dict[str, Any]:
    """What every answer of this service says of an edge.

    ``minimal`` (the graph canvas's list) leaves out the heavy fields:
    properties and timestamps. An edge loaded with its nodes names both ends.
    """
    row: dict[str, Any] = {
        "id": edge.id,
        "source_node_id": edge.source_node_id,
        "target_node_id": edge.target_node_id,
        "template_id": edge.template_id,
        "label": edge.label,
        "source_id": edge.source_id,
        "person_made": edge.person_made,
    }
    if not minimal:
        row |= {
            "properties": edge.properties,
            "created_at": edge.created_at,
            "updated_at": edge.updated_at,
        }
    if isinstance(edge, EdgeWithNodes):
        row["source_node"] = _endpoint(edge.source_node)
        row["target_node"] = _endpoint(edge.target_node)
    return row


class EdgeService:
    """Service for edge business logic.

    Thin wrapper around GraphRepository that provides validation
    and standardized error handling for edge operations.
    """

    def __init__(self, graph_repository: GraphRepositoryProtocol):
        """Initialize edge service.

        Args:
            graph_repository: GraphRepository implementation

        """
        self.graph_repository = graph_repository

    def list_edges(
        self,
        source_node_id: str | None = None,
        target_node_id: str | None = None,
        source_ids: list[str] | None = None,
        page: int = 1,
        page_size: int = 50,
        minimal: bool = False,
        with_nodes: bool = False,
        *,
        sort_by: EdgeSort | None = None,
        descending: bool = False,
    ) -> dict[str, Any]:
        """List edges with pagination.

        Args:
            source_node_id: Filter by source node (optional)
            target_node_id: Filter by target node (optional)
            source_ids: Filter by source document IDs (optional)
            page: Page number (1-indexed)
            page_size: Items per page
            minimal: If True, only load essential fields (excludes properties)
                     for better performance with large graphs
            with_nodes: If True, each edge dict also holds ``source_node`` and
                     ``target_node``: the id, label and template of its two nodes
                     (None for one that is gone)
            sort_by: What the whole list is ordered by before it is cut into pages
            descending: Sort the other way round

        Returns:
            Dict with keys:
                - data: List of edge dicts
                - pagination: Pagination metadata (total, page, page_size, etc.)

        """
        # Calculate skip from page
        skip = (page - 1) * page_size

        # Get total count. list_edges (below) hides disabled-source rows by
        # default, so the count must match or pagination over-reports.
        total = self.graph_repository.count_edges(
            source_node_id=source_node_id,
            target_node_id=target_node_id,
            source_ids=source_ids,
            include_disabled_sources=False,
        )

        # Get paginated edges
        edges = self.graph_repository.list_edges(
            source_node_id=source_node_id,
            target_node_id=target_node_id,
            source_ids=source_ids,
            skip=skip,
            limit=page_size,
            minimal=minimal,
            with_nodes=with_nodes,
            sort_by=sort_by,
            descending=descending,
        )

        return {
            "data": [_edge_row(edge, minimal=minimal) for edge in edges],
            "pagination": page_info(total=total, page=page, page_size=page_size),
        }

    def get_edge(self, edge_id: str) -> dict[str, Any]:
        """Get edge by ID.

        Args:
            edge_id: Edge ID

        Returns:
            Edge dictionary

        Raises:
            NotFoundError: If edge not found

        """
        # Here, not at the top: the resolution package imports this one's siblings back.
        from chaoscypher_core.services.graph.resolution.person_edits import edited_fields

        edge = self.graph_repository.get_edge(edge_id)

        if not edge:
            msg = "Edge"
            raise NotFoundError(msg, edge_id)

        return {
            **_edge_row(edge),
            "corrected_fields": edited_fields(self.graph_repository.edge_person_edits(edge_id)),
        }

    def create_edge(self, edge_create: EdgeCreate) -> dict[str, Any]:
        """Create new edge.

        Args:
            edge_create: Edge creation data

        Returns:
            Created edge dictionary

        Raises:
            NotFoundError: If source/target node or template not found
            ValidationError: If template is not an edge template

        """
        # Validate source node exists
        source_node = self.graph_repository.get_node(edge_create.source_node_id)
        if not source_node:
            msg = "Node"
            raise NotFoundError(msg, edge_create.source_node_id)

        # Validate target node exists
        target_node = self.graph_repository.get_node(edge_create.target_node_id)
        if not target_node:
            msg = "Node"
            raise NotFoundError(msg, edge_create.target_node_id)

        # Validate template exists
        template = self.graph_repository.get_template(edge_create.template_id)
        if not template:
            msg = "Template"
            raise NotFoundError(msg, edge_create.template_id)

        # Validate template is an edge template
        if template.template_type != "edge":
            msg = f"Template {edge_create.template_id} is not an edge template (type: {template.template_type})"
            raise ValidationError(msg)

        # An edge a caller makes with no source is the person's, text included (see create_node)
        by_person = edge_create.source_id is None
        edge = self.graph_repository.create_edge(
            edge_create, person_made=by_person, by_person=by_person
        )
        return _edge_row(edge)

    def update_edge(self, edge_id: str, edge_update: EdgeUpdate) -> dict[str, Any]:
        """Update existing edge, as a person's change (see ``NodeService.update_node``).

        Args:
            edge_id: Edge ID
            edge_update: Edge update data

        Returns:
            Updated edge dictionary

        Raises:
            NotFoundError: If edge not found

        """
        from chaoscypher_core.services.graph.management.release import edge_text_of_sources

        with self.graph_repository.write_locked():
            edge = self.graph_repository.update_edge(
                edge_id,
                edge_update,
                by_person=True,
                sources_say=edge_text_of_sources(self.graph_repository, edge_id),
            )
        if not edge:
            msg = "Edge"
            raise NotFoundError(msg, edge_id)

        return _edge_row(edge)

    def delete_edge(self, edge_id: str) -> None:
        """Delete edge by ID; a fact it had replaced is current again (``supersession.delete_edge``).

        Args:
            edge_id: Edge ID

        Raises:
            NotFoundError: If edge not found

        """
        success = delete_edge(self.graph_repository, edge_id)

        if not success:
            msg = "Edge"
            raise NotFoundError(msg, edge_id)
