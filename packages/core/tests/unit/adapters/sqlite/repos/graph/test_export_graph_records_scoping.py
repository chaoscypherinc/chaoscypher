# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""export_graph_records source-scoping: scoped export returns only in-scope edges.

Regression guard for the source-scoped à-la-carte CCX export path. The edge
query must be filtered by the in-scope node set at the SQL level and honour the
both-endpoints consistency rule, so a scoped export never leaks another source's
edges.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import GraphEdge, GraphNode, GraphTemplate, SourceRow
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository


@pytest.fixture
def _adapter(tmp_path: Path) -> Generator[SqliteAdapter, Any]:
    """Fresh file-backed adapter with schema created."""
    db_path = tmp_path / "app.db"
    engine = get_engine(str(db_path))
    SQLModel.metadata.create_all(engine, checkfirst=True)
    adapter = SqliteAdapter(str(db_path), database_name="default")
    adapter.connect()
    yield adapter
    adapter.disconnect()


@pytest.fixture
def seeded_repo(_adapter: SqliteAdapter):
    """Two sources, two nodes each, one intra-source edge each.

    src_a: nodes a1, a2 with edge a1 -> a2
    src_b: nodes b1, b2 with edge b1 -> b2
    """
    session = _adapter.session
    assert session is not None

    session.add(
        GraphTemplate(
            id="tpl_node_person",
            database_name="default",
            name="Person",
            template_type="node",
            color="#aaaaaa",
        )
    )
    session.add(
        GraphTemplate(
            id="t_knows",
            database_name="default",
            name="knows",
            template_type="edge",
            color="#bbbbbb",
        )
    )
    for src_id in ("src_a", "src_b"):
        session.add(
            SourceRow(
                id=src_id,
                database_name="default",
                filename=f"{src_id}.txt",
                filepath=f"/tmp/{src_id}.txt",
                title=src_id,
                source_type="text",
                status="committed",
                enabled=True,
            )
        )
    # Flush parents (templates + sources) so the FK targets exist before the
    # node inserts — the ORM does not track these DB-level FKs for insert
    # ordering (mirrors test_edge_upsert_dedup's fixture).
    session.flush()
    for node_id, src_id in [
        ("a1", "src_a"),
        ("a2", "src_a"),
        ("b1", "src_b"),
        ("b2", "src_b"),
    ]:
        session.add(
            GraphNode(
                id=node_id,
                database_name="default",
                graph_name="knowledge",
                template_id="tpl_node_person",
                label=node_id,
                source_id=src_id,
            )
        )
    session.commit()

    return GraphRepository(session, database_name="default")


@pytest.mark.asyncio
async def test_scoped_export_returns_only_in_scope_edges(seeded_repo: GraphRepository) -> None:
    """Exporting scoped to src_a returns only src_a's nodes and its intra-source edge."""
    from chaoscypher_core.models import EdgeCreate

    await seeded_repo.upsert_edges_batch(
        [
            EdgeCreate(
                template_id="t_knows",
                source_node_id="a1",
                target_node_id="a2",
                label="knows",
                properties={},
                source_id="src_a",
            ),
            EdgeCreate(
                template_id="t_knows",
                source_node_id="b1",
                target_node_id="b2",
                label="knows",
                properties={},
                source_id="src_b",
            ),
        ]
    )

    result = seeded_repo.export_graph_records(source_ids=["src_a"])

    node_ids = {n["id"] for n in result["nodes"]}
    assert node_ids == {"a1", "a2"}

    # Only src_a's edge survives; src_b's edge (b1 -> b2) is filtered out because
    # neither endpoint is in the exported node set.
    assert len(result["edges"]) == 1
    edge = result["edges"][0]
    assert edge["source_node_id"] == "a1"
    assert edge["target_node_id"] == "a2"


def test_unscoped_export_returns_all_records(seeded_repo: GraphRepository) -> None:
    """With no source_ids, the whole graph is exported (nodes present, no edge filter)."""
    result = seeded_repo.export_graph_records()
    node_ids = {n["id"] for n in result["nodes"]}
    assert node_ids == {"a1", "a2", "b1", "b2"}


def test_export_has_no_row_cap(seeded_repo: GraphRepository) -> None:
    """A graph past the old cap of 100,000 rows was cut short without a word."""
    from sqlalchemy import event

    statements: list[str] = []
    bind = seeded_repo.session.get_bind()

    def record(_conn, _cursor, statement, *_rest) -> None:
        statements.append(statement)

    event.listen(bind, "before_cursor_execute", record)
    try:
        result = seeded_repo.export_graph_records()
    finally:
        event.remove(bind, "before_cursor_execute", record)

    assert len(result["nodes"]) == 4
    assert statements and not [s for s in statements if "LIMIT" in s.upper()]


def _link(session, edge_id: str, source: str, target: str) -> None:
    session.add(
        GraphEdge(
            id=edge_id,
            database_name="default",
            template_id="t_knows",
            source_node_id=source,
            target_node_id=target,
            label="knows",
        )
    )


def test_a_relation_out_of_the_scope_is_counted(seeded_repo: GraphRepository) -> None:
    """An edge with one end in scope cannot travel, and the caller learns how many there were."""
    _link(seeded_repo.session, "inside", "a1", "a2")
    _link(seeded_repo.session, "across", "a1", "b1")
    _link(seeded_repo.session, "elsewhere", "b1", "b2")
    seeded_repo.session.commit()

    scoped = seeded_repo.export_graph_records(source_ids=["src_a"])
    whole = seeded_repo.export_graph_records()

    assert [edge["id"] for edge in scoped["edges"]] == ["inside"]
    assert scoped["edges_dropped"] == 1
    assert len(whole["edges"]) == 3
    assert whole["edges_dropped"] == 0


def test_vectors_are_read_only_when_asked_for(seeded_repo: GraphRepository) -> None:
    """They are most of the bytes; how long they are is known either way."""
    seeded_repo.session.get(GraphNode, "a1").embedding = [0.5, 0.25]
    seeded_repo.session.commit()

    plain = seeded_repo.export_graph_records()["nodes"]
    full = seeded_repo.export_graph_records(include_embeddings=True)["nodes"]

    assert [node["embedding_dimensions"] for node in plain] == [2, 0, 0, 0]
    assert not any("embedding" in node for node in plain)
    assert full[0]["embedding"] == [0.5, 0.25]


def test_nodes_and_edges_are_of_one_moment(
    seeded_repo: GraphRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A node and its edge committed between the two reads used to lose the edge."""
    database = Path(seeded_repo.session.get_bind().url.database)
    read = GraphRepository._export_rows
    reads: list[int] = []

    def _write_after_the_nodes(self: GraphRepository, stmt):
        yield from read(self, stmt)
        if not reads:
            with sqlite3.connect(database, timeout=5) as other:
                now = "2026-01-01 00:00:00.000000"
                other.execute(
                    "INSERT INTO graph_nodes (id, database_name, graph_name, template_id, label,"
                    " created_at, updated_at) VALUES ('late', 'default', 'knowledge',"
                    f" 'tpl_node_person', 'late', '{now}', '{now}')"
                )
                other.execute(
                    "INSERT INTO graph_edges (id, database_name, graph_name, template_id,"
                    " source_node_id, target_node_id, label, created_at, updated_at) VALUES"
                    f" ('late-edge', 'default', 'knowledge', 't_knows', 'late', 'a1', 'knows', '{now}', '{now}')"
                )
            other.close()
        reads.append(1)

    monkeypatch.setattr(GraphRepository, "_export_rows", _write_after_the_nodes)

    during = seeded_repo.export_graph_records()
    after = seeded_repo.export_graph_records()

    assert (len(during["nodes"]), len(during["edges"]), during["edges_dropped"]) == (4, 0, 0)
    assert (len(after["nodes"]), len(after["edges"]), after["edges_dropped"]) == (5, 1, 0)


def test_the_read_leaves_no_transaction_open(seeded_repo: GraphRepository) -> None:
    """An open one would hold the WAL back for as long as the session lives."""
    seeded_repo.export_graph_records()

    connection = seeded_repo.session.connection().connection.driver_connection
    assert connection.in_transaction is False
