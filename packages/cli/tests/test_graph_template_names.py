# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The graph commands take a template's ID or its exact name, against a real database.

Until 2026-12-24 they took IDs only: ``node create -t Person`` failed, and ``node list``
and ``link delete`` silently matched nothing for a name or a mistyped ID.
"""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner, Result
from sqlmodel import SQLModel

from chaoscypher_cli.commands.link.create import create as link_create
from chaoscypher_cli.commands.link.delete import delete as link_delete
from chaoscypher_cli.commands.node.create import create as node_create
from chaoscypher_cli.commands.node.list import list_nodes
from chaoscypher_cli.utils import templates as templates_module
from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import GraphTemplate
from chaoscypher_core.adapters.sqlite.repos import GraphRepository
from chaoscypher_core.app_config import get_settings
from chaoscypher_core.app_config.engine_factory import build_engine_settings
from chaoscypher_core.models import TemplateCreate
from chaoscypher_core.services.graph.management.edge import EdgeService
from chaoscypher_core.services.graph.management.node import NodeService
from chaoscypher_core.services.graph.management.template import TemplateService


_DB = "names"
# (id, name, kind). "Twin" is two node templates; "Person" is a node and an edge template;
# "tmpl_event" is one template's ID and another one's name.
_TEMPLATES = [
    ("tmpl_person", "Person", "node"),
    ("tmpl_event", "Event", "node"),
    ("tmpl_odd", "tmpl_event", "node"),
    ("tmpl_twin_a", "Twin", "node"),
    ("tmpl_twin_b", "Twin", "node"),
    ("edge_works", "Works at", "edge"),
    ("edge_person", "Person", "edge"),
]


@pytest.fixture
def graph(tmp_path: Path) -> Generator[SimpleNamespace]:
    """The graph services of a CLI context, on a database with ``_TEMPLATES``."""
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)))
    adapter = SqliteAdapter(str(db_path), database_name=_DB)
    adapter.connect()
    for template_id, name, kind in _TEMPLATES:
        adapter.session.add(
            GraphTemplate(id=template_id, database_name=_DB, name=name, template_type=kind)
        )
    adapter.session.commit()
    repository = GraphRepository(adapter.session, database_name=_DB)
    yield SimpleNamespace(
        template_service=TemplateService(repository),
        node_service=NodeService(
            repository,
            search_repository=MagicMock(),  # these commands read the graph only
            settings=build_engine_settings(get_settings()),
        ),
        edge_service=EdgeService(repository),
    )
    adapter.disconnect()


def _run(graph: SimpleNamespace, command: object, *args: str, typed: str | None = None) -> Result:
    module = command.callback.__module__  # type: ignore[attr-defined]
    with patch(f"{module}.get_context", return_value=graph):
        return CliRunner().invoke(command, [*args], input=typed)  # type: ignore[arg-type]


def _nodes(graph: SimpleNamespace) -> dict[str, dict[str, object]]:
    return {node["label"]: node for node in graph.node_service.list_nodes()["data"]}


@pytest.fixture
def two_nodes(graph: SimpleNamespace) -> tuple[str, str]:
    """Two nodes to link: their IDs."""
    for label in ("Ann", "Acme"):
        assert _run(graph, node_create, "-t", "tmpl_person", "-l", label).exit_code == 0
    nodes = _nodes(graph)
    return str(nodes["Ann"]["id"]), str(nodes["Acme"]["id"])


@pytest.mark.parametrize(
    ("named", "template_id"),
    [
        ("tmpl_person", "tmpl_person"),
        ("Person", "tmpl_person"),
        ("tmpl_event", "tmpl_event"),  # the ID wins over the other template's name
    ],
)
def test_node_create_takes_an_id_or_a_name(
    graph: SimpleNamespace, named: str, template_id: str
) -> None:
    result = _run(graph, node_create, "-t", named, "-l", "Ann")

    assert result.exit_code == 0, result.output
    assert _nodes(graph)["Ann"]["template_id"] == template_id


def test_the_wizard_takes_a_name(graph: SimpleNamespace) -> None:
    result = _run(graph, node_create, "-i", typed="Person\nAnn\ny\n")

    assert result.exit_code == 0, result.output
    assert _nodes(graph)["Ann"]["template_id"] == "tmpl_person"


def test_node_list_filters_by_name(graph: SimpleNamespace, two_nodes: tuple[str, str]) -> None:
    assert _run(graph, node_create, "-t", "Event", "-l", "Launch").exit_code == 0

    result = _run(graph, list_nodes, "-t", "Event", "-l", "50", "-f", "json")

    assert result.exit_code == 0, result.output
    assert [node["label"] for node in json.loads(result.output)["data"]] == ["Launch"]


def test_link_create_and_delete_take_a_name(
    graph: SimpleNamespace, two_nodes: tuple[str, str]
) -> None:
    ann, acme = two_nodes
    assert _run(graph, link_create, ann, acme, "-t", "Works at", "-b").exit_code == 0
    assert _run(graph, link_create, ann, acme, "-t", "Person", "-l", "own").exit_code == 0

    edges = graph.edge_service.list_edges()["data"]
    # Without --label a link carries the template's name, in both directions.
    assert sorted((edge["template_id"], edge["label"]) for edge in edges) == [
        ("edge_person", "own"),
        ("edge_works", "Works at"),
        ("edge_works", "Works at"),
    ]

    result = _run(graph, link_delete, "-s", ann, "-t", acme, "--type", "Works at", "-f")

    assert result.exit_code == 0, result.output
    left = graph.edge_service.list_edges()["data"]
    assert sorted((edge["template_id"], edge["source_node_id"]) for edge in left) == sorted(
        [("edge_person", ann), ("edge_works", acme)]
    )


def test_a_label_defaults_to_the_name_with_an_id_too(
    graph: SimpleNamespace, two_nodes: tuple[str, str]
) -> None:
    assert _run(graph, link_create, *two_nodes, "-t", "edge_works").exit_code == 0

    assert [edge["label"] for edge in graph.edge_service.list_edges()["data"]] == ["Works at"]


@pytest.mark.parametrize("unknown", ["Nobody", "person", "Works at"])
def test_an_unknown_node_template_is_an_error(graph: SimpleNamespace, unknown: str) -> None:
    """Another case is another name, and an edge template is no node template."""
    for command, args in (
        (node_create, ["-t", unknown, "-l", "Ann"]),
        (list_nodes, ["-t", unknown, "-l", "50"]),
        (list_nodes, ["-t", unknown, "-l", "50", "-f", "json"]),
    ):
        result = _run(graph, command, *args)
        assert result.exit_code == 1, result.output
        assert f"Template not found: {unknown}. " in result.output
        assert "graph template list --type node" in result.output
    assert _nodes(graph) == {}


def test_an_unknown_link_type_is_an_error_and_deletes_nothing(
    graph: SimpleNamespace, two_nodes: tuple[str, str]
) -> None:
    ann, acme = two_nodes
    assert _run(graph, link_create, ann, acme, "-t", "Works at").exit_code == 0
    edge_id = graph.edge_service.list_edges()["data"][0]["id"]

    for command, args in (
        (link_create, [ann, acme, "-t", "Event"]),
        (link_delete, ["-s", ann, "-t", acme, "--type", "Event", "-f"]),
        (link_delete, [edge_id, "--type", "Event", "-f"]),
    ):
        result = _run(graph, command, *args)
        assert result.exit_code == 1, result.output
        assert "Template not found: Event. " in result.output
        assert "graph template list --type edge" in result.output
    assert [edge["id"] for edge in graph.edge_service.list_edges()["data"]] == [edge_id]


@pytest.mark.parametrize("empty", ["", " "])
def test_an_empty_type_is_an_error_and_not_every_type(
    graph: SimpleNamespace, two_nodes: tuple[str, str], empty: str
) -> None:
    """``--type "$KIND"`` with KIND unset deleted every link between the two nodes."""
    ann, acme = two_nodes
    for link_type in ("Works at", "Person"):
        assert _run(graph, link_create, ann, acme, "-t", link_type).exit_code == 0
    edge_ids = {edge["id"] for edge in graph.edge_service.list_edges()["data"]}

    for command, args in (
        (link_delete, ["-s", ann, "-t", acme, "--type", empty, "-f"]),
        (link_delete, [min(edge_ids), "--type", empty, "-f"]),
        (link_create, [ann, acme, "-t", empty]),
        (list_nodes, ["-t", empty, "-l", "50"]),
    ):
        result = _run(graph, command, *args)
        assert result.exit_code == 1, result.output
        assert "The template is empty." in result.output
    # An empty LINK_ID is a link that does not exist, not "go by the two nodes".
    assert _run(graph, link_delete, "", "-s", ann, "-t", acme, "-f").exit_code == 1

    assert {edge["id"] for edge in graph.edge_service.list_edges()["data"]} == edge_ids


def test_an_id_of_the_other_kind_does_not_count(
    graph: SimpleNamespace, two_nodes: tuple[str, str]
) -> None:
    ann, acme = two_nodes
    assert _run(graph, link_create, ann, acme, "-t", "Works at").exit_code == 0

    for command, args, named, other in (
        (list_nodes, ["-t", "edge_works", "-l", "50"], "edge_works", "edge"),
        (node_create, ["-t", "edge_works", "-l", "Bob"], "edge_works", "edge"),
        (link_create, [ann, acme, "-t", "tmpl_person"], "tmpl_person", "node"),
        (
            link_delete,
            ["-s", ann, "-t", acme, "--type", "tmpl_person", "-f"],
            "tmpl_person",
            "node",
        ),
    ):
        result = _run(graph, command, *args)
        assert result.exit_code == 1, result.output
        assert f"Template not found: {named}. " in result.output
        assert f"the ID of a template of type {other}" in " ".join(result.output.split())
    assert len(graph.edge_service.list_edges()["data"]) == 1
    assert set(_nodes(graph)) == {"Ann", "Acme"}


def test_a_name_wins_over_an_id_of_the_other_kind(
    graph: SimpleNamespace, two_nodes: tuple[str, str]
) -> None:
    """Here ``tmpl_twin_a`` is a node template's ID and an edge template's name."""
    graph.template_service.create_template(TemplateCreate(name="tmpl_twin_a", template_type="edge"))

    result = _run(graph, link_create, *two_nodes, "-t", "tmpl_twin_a")

    assert result.exit_code == 0, result.output
    assert [edge["label"] for edge in graph.edge_service.list_edges()["data"]] == ["tmpl_twin_a"]


def test_a_link_deleted_by_its_id_must_be_of_the_type(
    graph: SimpleNamespace, two_nodes: tuple[str, str]
) -> None:
    assert _run(graph, link_create, *two_nodes, "-t", "Works at").exit_code == 0
    edge_id = graph.edge_service.list_edges()["data"][0]["id"]

    refused = _run(graph, link_delete, edge_id, "--type", "Person", "-f")

    assert refused.exit_code == 1, refused.output
    assert "is of type edge_works, not edge_person" in " ".join(refused.output.split())
    assert len(graph.edge_service.list_edges()["data"]) == 1

    assert _run(graph, link_delete, edge_id, "--type", "Works at", "-f").exit_code == 0
    assert graph.edge_service.list_edges()["data"] == []


def test_the_error_says_how_to_reach_a_template_of_a_disabled_source(
    graph: SimpleNamespace,
) -> None:
    result = _run(graph, list_nodes, "-t", "Nobody", "-l", "50")

    assert "disabled source is found by its ID only" in " ".join(result.output.split())


def test_a_name_of_two_templates_is_refused_with_both_ids(
    graph: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the two are on different pages of the list."""
    monkeypatch.setattr(templates_module, "_PAGE_SIZE", 1)

    for command, args in (
        (node_create, ["-t", "Twin", "-l", "Ann"]),
        (list_nodes, ["-t", "Twin", "-l", "50"]),
    ):
        result = _run(graph, command, *args)
        assert result.exit_code == 1, result.output
        assert "2 node templates are named 'Twin'" in result.output
        assert "tmpl_twin_a" in result.output and "tmpl_twin_b" in result.output
    assert _nodes(graph) == {}
