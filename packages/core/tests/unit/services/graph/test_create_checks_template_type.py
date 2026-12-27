# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A node is made on a node template and an edge on an edge template, both ways.

``EdgeService.create_edge`` refused a node template; ``NodeService.create_node``
checked only that the template existed, so the API, the CLI and its wizard
(whose first listed template is an edge template) made nodes on edge templates.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository import GraphRepository
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.models import EdgeCreate, NodeCreate, TemplateCreate
from chaoscypher_core.services.graph.management.edge import EdgeService
from chaoscypher_core.services.graph.management.node import NodeService
from chaoscypher_core.settings import EngineSettings


DB_NAME = "default"


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name=DB_NAME)
    a.connect()
    yield a
    a.disconnect()


def _templates(adapter: SqliteAdapter) -> tuple[str, str]:
    repo = GraphRepository(session=adapter.session, database_name=DB_NAME)
    node_tpl = repo.create_template(
        TemplateCreate(name="Person", template_type="node", properties=[]), is_system=True
    )
    edge_tpl = repo.create_template(
        TemplateCreate(name="knows", template_type="edge", properties=[]), is_system=True
    )
    return node_tpl.id, edge_tpl.id


def test_a_node_is_not_made_on_an_edge_template(adapter: SqliteAdapter) -> None:
    node_tpl, edge_tpl = _templates(adapter)
    service = NodeService.from_adapter(adapter, EngineSettings(current_database=DB_NAME))

    with pytest.raises(ValidationError, match="not a node template"):
        service.create_node(NodeCreate(template_id=edge_tpl, label="Weird"))

    assert service.list_nodes(page=1, page_size=50)["data"] == []
    assert service.create_node(NodeCreate(template_id=node_tpl, label="Ada"))["label"] == "Ada"


def test_an_edge_is_not_made_on_a_node_template(adapter: SqliteAdapter) -> None:
    node_tpl, _ = _templates(adapter)
    settings = EngineSettings(current_database=DB_NAME)
    nodes = NodeService.from_adapter(adapter, settings)
    a = nodes.create_node(NodeCreate(template_id=node_tpl, label="Ada"))
    b = nodes.create_node(NodeCreate(template_id=node_tpl, label="Bob"))

    with pytest.raises(ValidationError, match="not an edge template"):
        EdgeService(GraphRepository(session=adapter.session, database_name=DB_NAME)).create_edge(
            EdgeCreate(
                template_id=node_tpl, label="knows", source_node_id=a["id"], target_node_id=b["id"]
            )
        )
