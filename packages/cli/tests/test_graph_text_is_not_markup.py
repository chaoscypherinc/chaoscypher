# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``graph node`` and ``graph link`` print stored text as it is, never as Rich markup.

A label holding ``[/x]`` raised ``MarkupError`` after the write had gone through,
so ``node create`` saved the node and then exited 1; ``[bold]`` was swallowed.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from chaoscypher_cli.commands.link import link
from chaoscypher_cli.commands.node import node


TEXT = "Carol [/x] [bold]b[/bold]"

NODE = {
    "id": "n1",
    "label": TEXT,
    "template_id": "t1",
    "properties": {"note": TEXT},
}
EDGE = {
    "id": "e1",
    "label": TEXT,
    "source_node_id": "n1",
    "target_node_id": "n2",
    "template_id": "t1",
    "properties": {"note": TEXT},
}


def _context(template_type: str) -> SimpleNamespace:
    page = {"data": [EDGE], "pagination": {"has_next": False, "total_pages": 1, "total": 1}}
    nodes = MagicMock()
    nodes.get_node.return_value = NODE
    nodes.create_node.return_value = NODE
    nodes.update_node.return_value = NODE
    edges = MagicMock()
    edges.get_edge.return_value = EDGE
    edges.create_edge.return_value = EDGE
    edges.update_edge.return_value = EDGE
    edges.list_edges.return_value = page
    templates = MagicMock()
    templates.get_template.return_value = {"name": TEXT, "template_type": template_type}
    return SimpleNamespace(node_service=nodes, edge_service=edges, template_service=templates)


@pytest.mark.parametrize(
    ("group", "args"),
    [
        (node, ["create", "--template", "t1", "--label", TEXT]),
        (node, ["get", "n1", "--include-links"]),
        (node, ["update", "n1", "--label", TEXT]),
        (node, ["delete", "n1", "--force"]),
        (link, ["create", "n1", "n2", "--type", "t1", "--label", TEXT]),
        (link, ["get", "e1"]),
        (link, ["update", "e1", "--label", TEXT]),
    ],
    ids=lambda value: " ".join(value[:1]) if isinstance(value, list) else value.name,
)
def test_stored_text_prints_verbatim(
    group: object, args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    module = sys.modules[f"chaoscypher_cli.commands.{group.name}.{args[0]}"]  # type: ignore[attr-defined]
    context = _context("node" if group is node else "edge")
    with patch.object(module, "get_context", return_value=context):
        result = CliRunner().invoke(group, args)  # type: ignore[arg-type]

    assert result.exit_code == 0, result.output
    assert TEXT in result.output
