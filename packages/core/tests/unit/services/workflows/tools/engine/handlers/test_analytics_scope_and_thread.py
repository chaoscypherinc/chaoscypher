# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The whole-graph tools read their scope in SQL, on a thread and a session of their own.

``analyze_graph_structure`` and ``find_shortest_path`` loaded the first nodes up to the
listing's limit and dropped those outside the scope afterwards, so on a graph past the limit
they missed what they were asked about; and they did it on the event loop every other request
waits for. Run here on a real SQLite graph with a limit below its size.
"""

from __future__ import annotations

import threading
from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import GraphEdge, GraphNode, GraphTemplate, SourceRow
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.services.graph.engine.analytics import GraphAnalyticsService
from chaoscypher_core.services.workflows.tools.engine.handlers.analytics_handlers import (
    AnalyticsToolHandlers,
)


DB = "test"

# id, template, source: the scoped nodes ("z...") sort after more others than the limit holds.
NODES = [
    ("a1", "tpl-place", "s1"),
    ("a2", "tpl-place", "s1"),
    ("a3", "tpl-place", "s1"),
    ("z1", "tpl-person", "s2"),
    ("z2", "tpl-person", "s2"),
    ("z3", "tpl-person", "s2"),
]
# id, from, to: likewise the "z" edges, two of them parallel.
EDGES = [
    ("e1", "a1", "a2"),
    ("e2", "a2", "a3"),
    ("e3", "a3", "a1"),
    ("e4", "a1", "z1"),
    ("e7", "z1", "z2"),
    ("e8", "z1", "z2"),
]
LIMIT = 3


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    """A graph of two sources and two templates."""
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    adapter = SqliteAdapter(str(db_path), database_name=DB)
    adapter.connect()
    session = adapter.session
    with adapter.transaction():
        for tid, name in (("tpl-place", "Place"), ("tpl-person", "Person")):
            session.add(GraphTemplate(id=tid, database_name=DB, name=name, template_type="node"))
        for sid in ("s1", "s2"):
            session.add(SourceRow(id=sid, database_name=DB, filename=sid, filepath=f"/data/{sid}"))
    repo = GraphRepository(session, database_name=DB)
    with adapter.transaction():
        nodes = [
            GraphNode(
                id=nid,
                database_name=DB,
                graph_name="knowledge",
                template_id=tid,
                label=nid,
                source_id=sid,
            )
            for nid, tid, sid in NODES
        ]
        session.add_all(nodes)
        repo.attest_nodes(nodes)
    with adapter.transaction():
        for eid, start, end in EDGES:
            session.add(
                GraphEdge(
                    id=eid,
                    database_name=DB,
                    graph_name="knowledge",
                    template_id="tpl-place",
                    source_node_id=start,
                    target_node_id=end,
                    label="knows",
                    properties={},
                )
            )
    yield adapter
    adapter.disconnect()


def _tools(adapter: SqliteAdapter, limit: int = LIMIT) -> AnalyticsToolHandlers:
    graph = GraphRepository(adapter.session, database_name=DB)
    return AnalyticsToolHandlers(
        graph, MagicMock(), GraphAnalyticsService(graph), node_limit=limit, edge_limit=limit
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope",
    [
        {"source_ids": ["s2"]},
        {"template_ids": ["person"]},  # by name, as an agent writes it
        {"template_ids": ["TPL-PER"], "source_ids": ["s2"]},
    ],
)
async def test_a_scoped_analysis_reads_what_the_limit_would_have_cut(
    adapter: SqliteAdapter, scope: dict[str, list[str]]
) -> None:
    result = await _tools(adapter).analyze_graph_structure(**scope)

    numbers = result["statistics"]
    assert (numbers["node_count"], numbers["edge_count"]) == (3, 2)
    assert numbers["average_degree"] == pytest.approx(2 * 2 / 3)  # 2E/N, the lone z3 included
    assert [n["id"] for n in result["isolated_nodes"]] == ["z3"]


@pytest.mark.asyncio
async def test_a_template_no_node_has_gives_an_empty_analysis(adapter: SqliteAdapter) -> None:
    result = await _tools(adapter).analyze_graph_structure(template_ids=["volcano"])

    assert result["success"] is True
    assert result["statistics"]["node_count"] == 0
    assert result["statistics"]["edge_count"] == 0


@pytest.mark.asyncio
async def test_edges_to_nodes_left_out_are_not_counted(adapter: SqliteAdapter) -> None:
    result = await _tools(adapter, limit=4).analyze_graph_structure()

    # a1 a2 a3 z1 and the first four edges, all between them; one node fewer drops e4
    assert result["statistics"]["edge_count"] == 4
    cut = await AnalyticsToolHandlers(
        GraphRepository(adapter.session, database_name=DB),
        MagicMock(),
        GraphAnalyticsService(MagicMock()),
        node_limit=3,
        edge_limit=100,
    ).analyze_graph_structure()
    assert cut["statistics"]["edge_count"] == 3


@pytest.mark.asyncio
async def test_a_scoped_path_is_found_past_the_limit(adapter: SqliteAdapter) -> None:
    result = await _tools(adapter).find_shortest_path("z1", "z2", source_ids=["s2"])

    assert result["success"] is True
    assert result["length"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("scoped_session", [False, True])
async def test_the_graph_is_read_off_the_event_loop_on_its_own_session(
    adapter: SqliteAdapter, scoped_session: bool
) -> None:
    """Also inside a worker's ``session_scope``, whose session a thread must not share."""
    tools = _tools(adapter)
    threads: set[int] = set()
    engine = get_engine(str(adapter.db_path))

    def note(*_args: object) -> None:
        threads.add(threading.get_ident())

    async def run_both() -> None:
        in_use = adapter.session
        in_use.rollback()
        await tools.analyze_graph_structure(source_ids=["s2"])
        await tools.find_shortest_path("z1", "z2")
        assert not in_use.in_transaction()  # nothing was read through it

    event.listen(engine, "before_cursor_execute", note)
    try:
        if scoped_session:
            async with adapter.session_scope():
                await run_both()
        else:
            await run_both()
    finally:
        event.remove(engine, "before_cursor_execute", note)

    assert threads
    assert threading.get_ident() not in threads
