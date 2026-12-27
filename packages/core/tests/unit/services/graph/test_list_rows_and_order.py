# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What the node and edge services answer: whole rows, and lists in the order asked for.

Each service method built its own dict of the row by hand, and they had drifted:
only create said which source a node came from and whether a person made it. A
list came in id order alone, so the Entities and Relationships pages sorted the
50 rows they held, and dropped the workflow and lens nodes after the page and
its total were counted.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any, get_args

import pytest
from sqlalchemy import Connection, text
from sqlmodel import SQLModel, select

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import GraphEdge, GraphNode
from chaoscypher_core.adapters.sqlite.repos.graph.listing_order import edge_order, node_order
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.database.migrations.runner import upgrade_to_head
from chaoscypher_core.exceptions import EmbeddingLengthError
from chaoscypher_core.models import EdgeCreate, EdgeUpdate, NodeCreate, NodeUpdate, TemplateCreate
from chaoscypher_core.ports.graph import EdgeSort, NodeSort
from chaoscypher_core.services.graph.management.edge import EdgeService
from chaoscypher_core.services.graph.management.node import NodeService
from chaoscypher_core.settings import EngineSettings


@pytest.fixture
def repo(tmp_path: Path) -> Generator[GraphRepository]:
    path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(path)), checkfirst=True)
    adapter = SqliteAdapter(str(path), database_name="default")
    adapter.connect()
    yield GraphRepository(session=adapter.session, database_name="default")
    adapter.disconnect()


class _NoSearch:
    def index_node(self, node: object) -> None: ...

    def delete_node(self, node_id: str) -> None: ...


@pytest.fixture
def nodes(repo: GraphRepository) -> NodeService:
    return NodeService(repo, _NoSearch(), EngineSettings())  # type: ignore[arg-type]


@pytest.fixture
def edges(repo: GraphRepository) -> EdgeService:
    return EdgeService(repo)


def _template(repo: GraphRepository, name: str, kind: str = "node", id_: str | None = None) -> str:
    return repo.create_template(
        TemplateCreate(name=name, template_type=kind, properties=[]), custom_id=id_
    ).id


def _labels(page: dict) -> list[str]:
    return [row["label"] for row in page["data"]]


def test_every_answer_about_a_node_is_the_same_row(
    repo: GraphRepository, nodes: NodeService
) -> None:
    person = _template(repo, "Person")
    created = nodes.create_node(NodeCreate(template_id=person, label="Ada"))
    assert created["person_made"] is True

    keys = set(created)
    assert set(nodes.get_node(created["id"])) == keys
    assert set(nodes.update_node(created["id"], NodeUpdate(label="Ada L"))) == keys
    assert set(nodes.update_node_position(created["id"], 1, 2)) == keys
    listed = nodes.list_nodes()["data"][0]
    assert set(listed) == keys
    assert listed["person_made"] is True
    assert nodes.list_nodes(minimal=True)["data"][0]["person_made"] is True


def test_every_answer_about_an_edge_is_the_same_row(
    repo: GraphRepository, nodes: NodeService, edges: EdgeService
) -> None:
    person, knows = _template(repo, "Person"), _template(repo, "knows", "edge")
    a = nodes.create_node(NodeCreate(template_id=person, label="a"))["id"]
    b = nodes.create_node(NodeCreate(template_id=person, label="b"))["id"]
    created = edges.create_edge(
        EdgeCreate(template_id=knows, source_node_id=a, target_node_id=b, label="knows")
    )

    keys = set(created)
    # Asked for one edge, the answer also says what a person corrected.
    assert set(edges.get_edge(created["id"])) == keys | {"corrected_fields"}
    assert set(edges.update_edge(created["id"], EdgeUpdate(label="met"))) == keys
    assert set(edges.list_edges()["data"][0]) == keys
    with_nodes = edges.list_edges(with_nodes=True)["data"][0]
    assert set(with_nodes) == keys | {"source_node", "target_node"}
    assert with_nodes["person_made"] is True


def test_an_embedding_the_search_cannot_compare_is_refused_and_nothing_is_written(
    repo: GraphRepository, nodes: NodeService
) -> None:
    """It was stored, and the vector index silently took none of it."""
    person = _template(repo, "Person")
    size = nodes.settings.search.vector_dimensions
    short, right = [0.5] * 3, [0.5] * size
    words = f"has 3 values, but search needs {size} "

    with pytest.raises(EmbeddingLengthError, match=words):
        nodes.create_node(NodeCreate(template_id=person, label="Ada", embedding=short))
    assert nodes.list_nodes()["pagination"]["total"] == 0

    node = nodes.create_node(NodeCreate(template_id=person, label="Ada", embedding=right))
    with pytest.raises(EmbeddingLengthError, match=words):
        nodes.update_node(node["id"], NodeUpdate(label="Ada L", embedding=short))
    kept = nodes.get_node(node["id"])
    assert (kept["label"], len(kept["embedding"])) == ("Ada", size)


def test_an_empty_list_is_one_empty_page(nodes: NodeService, edges: EdgeService) -> None:
    for page in (nodes.list_nodes(), edges.list_edges()):
        assert page["pagination"]["total_pages"] == 1
        assert page["pagination"]["has_next"] is False


def test_a_sorted_list_is_in_order_across_its_pages(
    repo: GraphRepository, nodes: NodeService
) -> None:
    person = _template(repo, "Person")
    for label in ("beta", "Über", "Alpha", "élan", "gamma"):
        nodes.create_node(NodeCreate(template_id=person, label=label))

    pages = [
        label
        for page in (1, 2, 3)
        for label in _labels(nodes.list_nodes(page=page, page_size=2, sort_by="label"))
    ]
    # No case in any script; an accented letter comes after the plain ones.
    assert pages == ["Alpha", "beta", "gamma", "élan", "Über"]
    last_first = _labels(nodes.list_nodes(page_size=2, sort_by="label", descending=True))
    assert last_first == ["Über", "élan"]


def test_nodes_sort_by_template_name_and_by_their_counts(
    repo: GraphRepository, nodes: NodeService, edges: EdgeService
) -> None:
    # The ids sort the other way round from the names a person reads.
    zebra, apple = _template(repo, "Zebra", id_="t_a"), _template(repo, "apple", id_="t_z")
    knows, likes = _template(repo, "knows", "edge"), _template(repo, "likes", "edge")
    ids = {
        label: nodes.create_node(
            NodeCreate(template_id=template, label=label, properties=properties)
        )["id"]
        for label, template, properties in (
            ("hub", zebra, {}),
            ("mid", apple, {"x": 1, "y": 2}),
            ("leaf", zebra, {"x": 1}),
        )
    }
    for template, source, target in (
        (knows, "hub", "mid"),
        (knows, "leaf", "hub"),
        (likes, "hub", "mid"),
    ):
        edges.create_edge(
            EdgeCreate(
                template_id=template,
                source_node_id=ids[source],
                target_node_id=ids[target],
                label="e",
            )
        )

    def order(sort_by: str) -> list[str]:
        return _labels(nodes.list_nodes(sort_by=sort_by, descending=True))  # type: ignore[arg-type]

    assert _labels(nodes.list_nodes(sort_by="template"))[0] == "mid"
    assert order("edge_count") == ["hub", "mid", "leaf"]
    assert order("relationship_type_count")[-1] == "leaf"
    assert order("property_count") == ["mid", "leaf", "hub"]


def test_edges_sort_by_their_label_and_by_the_names_of_their_ends(
    repo: GraphRepository, nodes: NodeService, edges: EdgeService
) -> None:
    person, knows = _template(repo, "Person"), _template(repo, "knows", "edge")
    ids = {
        label: nodes.create_node(NodeCreate(template_id=person, label=label))["id"]
        for label in ("Ada", "bob", "Cy")
    }
    for label, source, target in (("z", "Ada", "Cy"), ("m", "Cy", "bob"), ("A", "bob", "Ada")):
        edges.create_edge(
            EdgeCreate(
                template_id=knows,
                source_node_id=ids[source],
                target_node_id=ids[target],
                label=label,
            )
        )

    assert _labels(edges.list_edges(sort_by="label")) == ["A", "m", "z"]
    assert _labels(edges.list_edges(sort_by="source")) == ["z", "A", "m"]
    assert _labels(edges.list_edges(sort_by="target", descending=True)) == ["z", "m", "A"]


@pytest.fixture
def new_database(tmp_path: Path) -> Generator[Connection]:
    """A database as the migrations build it, with no ``ANALYZE`` figures.

    Without them the order the indexes were made in decides between two plans,
    and ``create_all`` makes them in any order.
    """
    upgrade_to_head(tmp_path / "app.db")
    with get_engine(str(tmp_path / "app.db")).connect() as conn:
        figures = text("SELECT count(*) FROM sqlite_master WHERE name = 'sqlite_stat1'")
        assert conn.execute(figures).scalar_one() == 0
        yield conn


def _reads_of_every_edge(conn: Connection, statement: Any) -> list[str]:
    """The steps of the plan that search the edges by their database alone."""
    sql = statement.compile(conn, compile_kwargs={"literal_binds": True})
    plan = [row.detail for row in conn.execute(text(f"EXPLAIN QUERY PLAN {sql}"))]
    assert [step for step in plan if "graph_" in step], plan
    return [
        step for step in plan if "graph_edges USING" in step and step.endswith("(database_name=?)")
    ]


def test_no_sort_reads_every_edge_once_per_row_on_a_database_without_statistics(
    new_database: Connection,
) -> None:
    """SQLite took the database-wide index for an OR of two ends, once for each listed node."""
    sorts = [
        select(GraphNode.id).order_by(node_order(sort, descending=False))
        for sort in get_args(NodeSort)
    ] + [
        select(GraphEdge.id).order_by(edge_order(sort, descending=False))
        for sort in get_args(EdgeSort)
    ]
    assert len(sorts) > 5
    for statement in sorts:
        assert _reads_of_every_edge(new_database, statement) == [], str(statement)


def test_a_list_without_system_nodes_fills_its_pages_and_counts_only_what_it_shows(
    repo: GraphRepository, nodes: NodeService
) -> None:
    person = _template(repo, "Person")
    lens = _template(repo, "Lens", id_="system_lens")
    for n in range(3):
        repo.create_node(NodeCreate(template_id=lens, label=f"lens {n}"), custom_id=f"a{n}")
        repo.create_node(NodeCreate(template_id=person, label=f"person {n}"), custom_id=f"b{n}")

    page = nodes.list_nodes(page_size=2, include_system=False)
    assert _labels(page) == ["person 0", "person 1"]
    assert page["pagination"]["total"] == 3
    assert nodes.list_nodes()["pagination"]["total"] == 6
