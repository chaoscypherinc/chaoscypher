# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The one check of a node a tool call names against the call's source scope."""

from typing import TYPE_CHECKING, Any

from chaoscypher_core.ports.search import item_in_source_scope


if TYPE_CHECKING:
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol


def scope_error(node: Any, source_ids: list[str] | None) -> str | None:
    """Why ``node`` may not be read or written under ``source_ids``, None when it may.

    A node merged from several sources is in the scope of each
    (:func:`~chaoscypher_core.ports.search.item_in_source_scope`, #795).

    Args:
        node: Node object (its ``member_source_ids``, else its ``source_id``).
        source_ids: Allowed source IDs (None or empty: no restriction).

    """
    if not source_ids or item_in_source_scope(node, frozenset(source_ids)):
        return None
    return f"Node '{node.label}' is not accessible in the current source scope"


def named_node_scope_error(
    graph: GraphRepositoryProtocol, node_id: str, source_ids: list[str] | None
) -> str | None:
    """:func:`scope_error` for a node named by id; None too when there is no such node."""
    if not source_ids:
        return None
    node = graph.get_node(node_id, include_embedding=False)
    return scope_error(node, source_ids) if node else None
