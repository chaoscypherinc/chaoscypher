# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The canvas and its neighbours count what they leave out, on a real database.

``truncated`` compared whole-database counts with the cap, so a small
``source_ids`` view of a large graph read as cut and one that was cut by its
filter could not be told; a graph exactly at the cap read as cut too. Source
groups past the first page of sources were missing, and a hub's link totals
stopped at the list limit.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.exceptions import OperationError
from chaoscypher_core.models import EdgeCreate, NodeCreate, TemplateCreate
from chaoscypher_cortex.features.graph.grounding_service import GroundingService
from chaoscypher_cortex.features.graph.service import GraphService


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(db_path), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="test")
    a.connect()
    yield a
    a.disconnect()


@pytest.fixture
def repo(adapter: SqliteAdapter) -> GraphRepository:
    """A hub linked to four others."""
    assert adapter.session is not None
    repo = GraphRepository(adapter.session, database_name="test")
    repo.create_template(TemplateCreate(name="person", template_type="node"), custom_id="person")
    repo.create_template(TemplateCreate(name="knows", template_type="edge"), custom_id="knows")
    for nid in ("hub", "a", "b", "c", "d"):
        repo.create_node(NodeCreate(template_id="person", label=nid), custom_id=nid)
    for nid in ("a", "b", "c", "d"):
        repo.create_edge(
            EdgeCreate(template_id="knows", source_node_id="hub", target_node_id=nid, label="k")
        )
    return repo


def _settings(*, nodes: int = 100, edges: int = 100, page: int = 100) -> MagicMock:
    settings = MagicMock()
    settings.pagination.canvas_max_nodes = nodes
    settings.pagination.canvas_max_edges = edges
    settings.pagination.graph_list_page_size = page
    settings.batching.edge_list_limit = 3
    return settings


@pytest.mark.parametrize(
    ("nodes", "edges", "cut", "shown"),
    [(5, 4, False, (5, 4)), (4, 4, True, (4, 4)), (5, 3, True, (5, 3))],
)
def test_truncated_means_some_were_left_out(
    repo: GraphRepository, nodes: int, edges: int, cut: bool, shown: tuple[int, int]
) -> None:
    data = GraphService(repo, settings=_settings(nodes=nodes, edges=edges)).get_canvas_data()
    assert data["truncated"] is cut
    assert (data["total_nodes"], data["total_edges"]) == shown


def test_a_small_filtered_view_of_a_large_graph_is_whole(repo: GraphRepository) -> None:
    data = GraphService(repo, settings=_settings(nodes=2, edges=2)).get_canvas_data(["no-source"])
    assert data["nodes"] == []
    assert data["truncated"] is False


def test_a_hub_reports_all_its_links(repo: GraphRepository) -> None:
    result = GroundingService(repo, _settings()).get_node_with_edges("hub")
    assert len(result.outgoing_edges) == 3
    assert (result.total_outgoing, result.total_incoming) == (4, 0)


def test_source_groups_cover_every_page_of_sources(adapter: SqliteAdapter) -> None:
    for i in range(5):
        adapter.create_source(
            {
                "id": f"s{i}",
                "database_name": "test",
                "filename": f"{i}.pdf",
                "filepath": f"/tmp/{i}.pdf",
                "file_type": "pdf",
                "file_size": 1,
                "content_hash": str(i),
                "status": "committed",
            }
        )
    adapter.get_entity_uris_grouped_by_source = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda database_name, source_ids: {sid: [f"n-{sid}"] for sid in source_ids}
    )
    service = GraphService(MagicMock(), adapter, "test", _settings(page=2))

    assert sorted(g["source_id"] for g in service.get_source_groups()) == [
        f"s{i}" for i in range(5)
    ]


def test_a_canvas_without_settings_fails_with_our_own_error(repo: GraphRepository) -> None:
    with pytest.raises(OperationError):
        GraphService(repo).get_canvas_data()
