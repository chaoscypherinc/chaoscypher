# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The graph tools an agent reads with keep to the source scope, and filter before their limit.

On a real SQLite graph: Anna and Boris come from ``src-a``, Carl and Dora from
``src-b``; the hub has 30 edges of one type before its few of another.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from chaoscypher_core.adapters.sqlite.models import GraphEdge, GraphNode, GraphTemplate, SourceRow
from chaoscypher_core.adapters.sqlite.repos import GraphRepository
from chaoscypher_core.services.workflows.tools.engine.executor import ToolExecutorService


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter

NODES = {
    "anna": "src-a",
    "boris": "src-a",
    "eva": "src-a",
    "carl": "src-b",
    "dora": "src-b",
    "hub": "src-a",
    **{f"leaf{i:02d}": "src-a" for i in range(30)},
}
EDGES = [
    ("e1", "anna", "boris", "knows"),
    ("e2", "anna", "carl", "knows"),
    ("e3", "dora", "anna", "knows"),
    ("e4", "carl", "eva", "knows"),
    *[(f"h{i:02d}", "hub", f"leaf{i:02d}", "contains") for i in range(30)],
    ("z1", "hub", "anna", "likes"),
    ("z2", "boris", "hub", "likes"),
]


@pytest.fixture
def graph_repo(integration_adapter: SqliteAdapter) -> GraphRepository:
    """The two-source graph above."""
    assert integration_adapter.session is not None
    repo = GraphRepository(integration_adapter.session, database_name="default")
    now = datetime.now(UTC)
    for tid, kind in (("tpl", "node"), ("rel", "edge")):
        repo.session.add(
            GraphTemplate(
                id=tid,
                database_name="default",
                name=tid,
                template_type=kind,
                created_at=now,
                updated_at=now,
            )
        )
    for src in ("src-a", "src-b"):
        repo.session.add(
            SourceRow(id=src, database_name="default", filename=src, filepath=src, enabled=True)
        )
    repo.session.maybe_commit()
    common = {"database_name": "default", "graph_name": "knowledge"}
    for nid, src in NODES.items():
        repo.session.add(
            GraphNode(id=nid, label=nid.title(), template_id="tpl", source_id=src, **common)
        )
    repo.session.maybe_commit()
    for eid, start, end, label in EDGES:
        repo.session.add(
            GraphEdge(
                id=eid,
                source_node_id=start,
                target_node_id=end,
                label=label,
                template_id="rel",
                source_id=NODES[start],
                **common,
            )
        )
    repo.session.maybe_commit()
    repo.session.expire_all()
    return repo


def tools(repo: GraphRepository, *sources: str) -> ToolExecutorService:
    """The tools as a chat scoped to ``sources`` has them; none: no scope."""
    return ToolExecutorService(
        graph_repository=repo,
        search_repository=MagicMock(),
        scope={"source_ids": list(sources)} if sources else None,
    )


def text(answer: dict[str, Any]) -> str:
    """The whole answer, to look for anything of the other source."""
    return repr(answer).lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "argument"),
    [
        ("get_node_edges", "node_id"),
        ("get_node_context", "node_id"),
        ("traverse_path", "start_node_id"),
    ],
)
async def test_a_node_outside_the_scope_is_refused(
    graph_repo: GraphRepository, tool: str, argument: str
) -> None:
    """Asking about another source's node by its id tells nothing about its edges."""
    answer = await tools(graph_repo, "src-a").execute_tool(tool, {argument: "carl"})

    assert answer["success"] is False
    assert "scope" in answer["error"]
    assert "eva" not in text(answer)


@pytest.mark.asyncio
async def test_node_edges_and_context_name_no_node_outside_the_scope(
    graph_repo: GraphRepository,
) -> None:
    """Edges that leave the scope are left out, not shown as unknown."""
    scoped = tools(graph_repo, "src-a")

    edges = await scoped.execute_tool("get_node_edges", {"node_id": "anna"})
    context = await scoped.execute_tool("get_node_context", {"node_id": "anna"})
    listed = await scoped.execute_tool("list_edges", {"node_id": "anna"})

    assert {e["edge_id"] for e in edges["edges"]} == {"e1", "z1"}
    assert [e["edge_id"] for e in context["outgoing_edges"]] == ["e1"]
    assert [e["edge_id"] for e in context["incoming_edges"]] == ["z1"]
    assert context["edge_summary"]["total_related_nodes"] == 2
    assert {e["id"] for e in listed["edges"]} == {"e1", "z1"}
    for answer in (edges, context, listed):
        assert "carl" not in text(answer)
        assert "dora" not in text(answer)


@pytest.mark.asyncio
async def test_traverse_does_not_walk_through_the_other_source(
    graph_repo: GraphRepository,
) -> None:
    """Eva is reachable from Anna only through Carl, who is out of the scope."""
    call = {"start_node_id": "anna", "edge_types": ["knows"], "max_depth": 3}

    scoped = await tools(graph_repo, "src-a").execute_tool("traverse_path", call)
    whole = await tools(graph_repo).execute_tool("traverse_path", call)

    assert [r["node"]["id"] for r in scoped["results"]] == ["boris"]
    assert "carl" not in text(scoped)
    assert {r["node"]["id"] for r in whole["results"]} == {"boris", "carl", "dora", "eva"}


@pytest.mark.asyncio
async def test_traverse_returns_no_more_than_its_limit(graph_repo: GraphRepository) -> None:
    """One hub used to fill the answer past the limit."""
    answer = await tools(graph_repo).execute_tool(
        "traverse_path", {"start_node_id": "hub", "limit": 5}
    )

    assert answer["nodes_found"] == 5


@pytest.mark.asyncio
async def test_filters_apply_before_the_limit(graph_repo: GraphRepository) -> None:
    """The hub's two "likes" edges come after thirty others in id order."""
    whole = tools(graph_repo)

    typed = await whole.execute_tool(
        "get_node_edges", {"node_id": "hub", "edge_type": "likes", "limit": 5}
    )
    outgoing = await whole.execute_tool(
        "get_node_edges",
        {"node_id": "hub", "edge_type": "likes", "direction": "outgoing", "limit": 5},
    )
    of_hub = await whole.execute_tool("list_edges", {"node_id": "hub", "limit": 32})
    capped = await whole.execute_tool("get_node_edges", {"node_id": "hub", "limit": 5})

    assert {e["edge_id"] for e in typed["edges"]} == {"z1", "z2"}
    assert [e["edge_id"] for e in outgoing["edges"]] == ["z1"]
    assert of_hub["count"] == 32
    assert capped["count"] == 5


@pytest.mark.asyncio
async def test_an_edge_cannot_be_made_to_a_node_outside_the_scope(
    graph_repo: GraphRepository,
) -> None:
    """``create_edge`` took ``source_ids`` and ignored it."""
    scoped = tools(graph_repo, "src-a")
    ends = {"source_node_id": "anna", "template_id": "rel", "label": "knows"}

    refused = await scoped.execute_tool("create_edge", {**ends, "target_node_id": "dora"})
    made = await scoped.execute_tool("create_edge", {**ends, "target_node_id": "eva"})

    assert refused["success"] is False
    assert "scope" in refused["error"]
    assert made["success"] is True


@pytest.mark.asyncio
async def test_a_call_narrows_the_scope_and_never_widens_it(graph_repo: GraphRepository) -> None:
    """The scope wins over other sources; fewer of its own are the call's to choose."""
    both = tools(graph_repo, "src-a", "src-b")
    only_a = tools(graph_repo, "src-a")

    narrowed = await both.execute_tool("list_edges", {"node_id": "anna", "source_ids": ["src-a"]})
    wide = await only_a.execute_tool(
        "list_edges", {"node_id": "anna", "source_ids": ["src-a", "src-b"]}
    )
    outside = await only_a.execute_tool("list_edges", {"node_id": "carl", "source_ids": ["src-b"]})

    assert {e["id"] for e in narrowed["edges"]} == {"e1", "z1"}
    assert {e["id"] for e in wide["edges"]} == {"e1", "z1"}
    assert outside["success"] is False
    assert "edges" not in outside


@pytest.mark.asyncio
async def test_update_node_merges_properties_and_null_removes_one(
    graph_repo: GraphRepository,
) -> None:
    """The schema promised a merge; a one-field edit used to drop every other property."""
    from chaoscypher_core.models import NodeUpdate

    graph_repo.update_node(
        "anna", NodeUpdate(properties={"aliases": ["Ann"], "definition": "A nurse", "age": 2})
    )

    answer = await tools(graph_repo).execute_tool(
        "update_node", {"node_id": "anna", "properties": {"age": 3, "definition": None}}
    )

    assert answer["success"] is True
    node = graph_repo.get_node("anna")
    assert node is not None
    assert node.properties == {"aliases": ["Ann"], "age": 3}
    assert node.label == "Anna"
