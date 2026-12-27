# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The template a tool call names, by its id or its exact name.

``create_node``, ``create_edge`` and ``list_nodes`` take a template by id or name. A write
naming a shipped template the database lost restores it first (``templates.restore``), so
its foreign key holds. A name finds the database's own template before a shipped one of
that name; a name or id that is neither answers ``UNKNOWN_TEMPLATE``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from chaoscypher_core.templates.default_templates import shipped_template
from chaoscypher_core.templates.restore import restore_shipped_template


if TYPE_CHECKING:
    from chaoscypher_core.ports.graph import GraphRepositoryProtocol


def resolve_template(
    graph: GraphRepositoryProtocol,
    template_id: str,
    template_type: str,
    *,
    restore_shipped: bool = False,
) -> str | dict[str, Any]:
    """The template's id, given its id or its exact name; else the failure to answer.

    By id first. With ``restore_shipped`` (a write is about to name it), a shipped template's
    id the database lacks is restored and answered. By name, among the templates of
    ``template_type``: the database's own (not shipped) template wins, since a database an
    earlier release built holds the client's ``Person`` or ``related_to`` and its rows, and
    every open now adds the shipped one of the same name; two of its own of that name answer
    ``AMBIGUOUS_TEMPLATE`` with their ids. A shipped one answers when the database has none
    of its own. An id of the other kind of template answers ``WRONG_TEMPLATE_TYPE``, anything
    else ``UNKNOWN_TEMPLATE``.
    """
    stored = graph.get_template(template_id)
    if stored is not None and stored.template_type == template_type:
        return template_id
    shipped = shipped_template(template_id) if restore_shipped and stored is None else None
    if shipped is not None and shipped["template_type"] == template_type:
        restore_shipped_template(graph, template_id)
        return template_id
    by_name = _template_by_name(graph, template_id, template_type)
    if by_name is not None:
        return by_name
    if stored is not None or shipped is not None:
        return wrong_template_type(template_id, template_type)
    return unknown_template(template_id)


def _template_by_name(
    graph: GraphRepositoryProtocol, name: str, template_type: str
) -> str | dict[str, Any] | None:
    """The id of the one template of that kind and name; several answer ambiguous, none None."""
    named = [t for t in graph.list_templates(template_type=template_type) if t.name == name]
    own = [t.id for t in named if not t.is_system]
    if len(own) > 1:
        return ambiguous_template(name, own)
    if own:
        return own[0]
    return named[0].id if named else None


def ambiguous_template(name: str, template_ids: list[str]) -> dict[str, Any]:
    """The answer to a call naming a template by a name more than one of the database's own has."""
    return {
        "success": False,
        "error": f"Ambiguous template: {name} names {', '.join(template_ids)}; give one id.",
        "code": "AMBIGUOUS_TEMPLATE",
        "template_ids": template_ids,
    }


def wrong_template_type(template_id: str, wanted: str) -> dict[str, Any]:
    """The answer to a call naming an edge template for a node, or the reverse."""
    kinds = {"node": "a node template", "edge": "an edge template"}
    actual = kinds["edge" if wanted == "node" else "node"]
    return {
        "success": False,
        "error": f"{template_id} is {actual}; this call takes {kinds[wanted]}.",
        "code": "WRONG_TEMPLATE_TYPE",
    }


def unknown_template(template_id: str) -> dict[str, Any]:
    """The answer to a call naming a template the database does not have."""
    return {
        "success": False,
        "error": f"Unknown template: {template_id}",
        "code": "UNKNOWN_TEMPLATE",
    }
