# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What a sorted list of nodes or edges is ordered by, as one SQL expression per sort.

A page is cut from the whole list in this order, so a person who sorts by a
column sees the whole list's first rows and not the first of the rows they
happened to hold. Text is folded as the label search folds it
(:mod:`chaoscypher_core.adapters.sqlite.text_match`): no case, in any script.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, literal_column
from sqlmodel import select

from chaoscypher_core.adapters.sqlite.models import GraphEdge, GraphNode, GraphTemplate


if TYPE_CHECKING:
    from chaoscypher_core.ports.graph import EdgeSort, NodeSort


def _of_node(statement: Any) -> Any:
    """``statement``'s one value for the listed node."""
    return statement.correlate(GraphNode).scalar_subquery()


def _count_at(end: Any) -> Any:
    """How many edges have the listed node at ``end``."""
    return _of_node(
        select(func.count(GraphEdge.id)).where(
            GraphEdge.database_name == GraphNode.database_name, end == GraphNode.id
        )
    )


def _label_at(end: Any) -> Any:
    """The folded label of the node at the listed edge's ``end``."""
    return (
        select(func.text_fold(GraphNode.label))
        .where(GraphNode.id == end)
        .correlate(GraphEdge)
        .scalar_subquery()
    )


_NODE_ORDER: dict[NodeSort, Any] = {
    "label": func.text_fold(GraphNode.label),
    "template": _of_node(
        select(func.text_fold(GraphTemplate.name)).where(GraphTemplate.id == GraphNode.template_id)
    ),
    "edge_count": _count_at(GraphEdge.source_node_id) + _count_at(GraphEdge.target_node_id),
    # Two lookups, each on its end's index: for an OR of the two ends SQLite reads
    # every edge of the database for each node when it has no ANALYZE figures.
    "relationship_type_count": literal_column(
        "(SELECT count(DISTINCT t) FROM ("
        "SELECT template_id AS t FROM graph_edges "
        "WHERE database_name = graph_nodes.database_name AND source_node_id = graph_nodes.id "
        "UNION ALL SELECT template_id FROM graph_edges "
        "WHERE database_name = graph_nodes.database_name AND target_node_id = graph_nodes.id))"
    ),
    # A JSON null holds one value to json_each, and no property.
    "property_count": literal_column(
        "(SELECT count(*) FROM json_each(graph_nodes.properties) AS p WHERE p.key IS NOT NULL)"
    ),
}

_EDGE_ORDER: dict[EdgeSort, Any] = {
    "label": func.text_fold(GraphEdge.label),
    "source": _label_at(GraphEdge.source_node_id),
    "target": _label_at(GraphEdge.target_node_id),
}


def node_order(sort_by: NodeSort | None, *, descending: bool) -> Any:
    """What nodes sorted by ``sort_by`` are ordered by; None leaves the list in id order."""
    return _directed(_NODE_ORDER[sort_by], descending) if sort_by else None


def edge_order(sort_by: EdgeSort | None, *, descending: bool) -> Any:
    """What edges sorted by ``sort_by`` are ordered by; None leaves the list in id order."""
    return _directed(_EDGE_ORDER[sort_by], descending) if sort_by else None


def _directed(expression: Any, descending: bool) -> Any:
    """The order of ``expression``, largest first when ``descending``."""
    return expression.desc() if descending else expression.asc()
