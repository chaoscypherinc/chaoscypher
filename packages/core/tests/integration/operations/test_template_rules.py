# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Every way to a template keeps the same rules: the service, a batch, and the agents' tools.

On a real SQLite graph with one built-in template, one in use and one free.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError as InvalidModel

from chaoscypher_core.adapters.sqlite.models import GraphNode, GraphTemplate
from chaoscypher_core.adapters.sqlite.repos import GraphRepository
from chaoscypher_core.app_config import Settings
from chaoscypher_core.constants import QUEUE_LLM
from chaoscypher_core.exceptions import AuthorizationError, ConflictError
from chaoscypher_core.models import TemplateCreate, TemplateUpdate
from chaoscypher_core.operations.bulk.bulk_service import BulkOperationsService
from chaoscypher_core.operations.bulk.bulk_template_ops import bulk_templates_handler
from chaoscypher_core.queue import queue_client
from chaoscypher_core.services.graph.management.template import TemplateService
from chaoscypher_core.services.workflows.tools.engine.executor import ToolExecutorService


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter

BUILT_IN = "system_template_person"


@pytest.fixture
def graph_repo(integration_adapter: SqliteAdapter) -> GraphRepository:
    """The three templates above."""
    assert integration_adapter.session is not None
    repo = GraphRepository(integration_adapter.session, database_name="default")
    now = datetime.now(UTC)
    for tid in (BUILT_IN, "used", "free"):
        repo.session.add(
            GraphTemplate(
                id=tid,
                database_name="default",
                name=tid.title(),
                template_type="node",
                is_system=tid == BUILT_IN,
                created_at=now,
                updated_at=now,
            )
        )
    repo.session.maybe_commit()
    for nid, tid in (("n1", "used"), ("n2", BUILT_IN)):
        repo.session.add(
            GraphNode(
                id=nid, label=nid, template_id=tid, database_name="default", graph_name="knowledge"
            )
        )
    repo.session.maybe_commit()
    return repo


async def batch(
    repo: GraphRepository,
    *operations: tuple[str, dict[str, Any]],
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Run a batch as the queue's worker does."""
    data = {"operations": [{"operation": op, "data": values} for op, values in operations]}
    service = BulkOperationsService(graph_repository=repo, settings=settings)
    return await bulk_templates_handler(service, data)


def test_the_service_refuses_a_built_in_template(graph_repo: GraphRepository) -> None:
    """``force`` deleted it, and every node using it."""
    service = TemplateService(graph_repo)

    with pytest.raises(AuthorizationError):
        service.update_template(BUILT_IN, TemplateUpdate(name="Mine"))
    with pytest.raises(AuthorizationError):
        service.delete_template(BUILT_IN, force=True)

    assert graph_repo.get_template(BUILT_IN) is not None
    assert graph_repo.get_node("n2") is not None


def test_a_template_in_use_is_a_conflict_that_names_its_users(graph_repo: GraphRepository) -> None:
    """A bare ``ValueError`` made every other one read as "in use" to the API and the tools."""
    with pytest.raises(ConflictError, match="in use by 1 nodes") as refused:
        TemplateService(graph_repo).delete_template("used")

    assert refused.value.details == {"template_id": "used", "nodes": 1, "edges": 0}
    assert graph_repo.get_template("used") is not None


def test_a_template_is_for_nodes_or_edges() -> None:
    """Any other word was stored, and the template showed in neither filtered list."""
    with pytest.raises(InvalidModel, match="template_type"):
        TemplateCreate(name="Mine", template_type="banana")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "vector", [{"embedding": [1.0]}, {"embedding_model": "m"}, {"embedding_dimensions": 1}]
)
def test_an_update_carries_no_vector(vector: dict[str, Any]) -> None:
    """The workers write a template's vector; a person's edit could overwrite it."""
    with pytest.raises(InvalidModel, match="Extra inputs"):
        TemplateUpdate(**vector)


def test_usage_is_counted_unless_the_caller_has_no_use_for_it(graph_repo: GraphRepository) -> None:
    """The API's list ran two counting queries a page and dropped the answer."""
    service = TemplateService(graph_repo)

    counted = {t["id"]: t["node_count"] for t in service.list_templates()["data"]}
    plain = service.list_templates(include_usage=False)["data"]

    assert counted == {BUILT_IN: 1, "used": 1, "free": 0}
    assert {t["id"] for t in plain} == set(counted)
    assert not any("node_count" in t or "edge_count" in t for t in plain)


@pytest.mark.asyncio
async def test_a_batch_cannot_write_a_vector(graph_repo: GraphRepository) -> None:
    answer = await batch(graph_repo, ("update", {"id": "free", "embedding": [1.0]}))

    assert (answer["success"], answer["failed"]) == (0, 1)
    row = graph_repo.session.get(GraphTemplate, "free")
    assert row is not None
    assert row.embedding is None


@pytest.mark.asyncio
async def test_a_batch_keeps_the_rules_and_does_the_rest(graph_repo: GraphRepository) -> None:
    """One refused operation used to fail every delete of the batch, and none was refused by rule."""
    answer = await batch(
        graph_repo,
        ("create", {"name": "system_mine", "template_type": "node"}),
        ("create", {"name": "Mine", "template_type": "node"}),
        ("update", {"id": BUILT_IN, "name": "Renamed"}),
        ("update", {"id": "used", "name": "Still used"}),
        ("delete", {"id": BUILT_IN, "force": True}),
        ("delete", {"id": "used"}),
        ("delete", {"id": "free"}),
        ("delete", {"id": "gone"}),
        ("rename", {"id": "used"}),
    )

    assert answer["success"] == 3
    assert answer["failed"] == 6
    assert [r["operation"] for r in answer["results"]] == ["create", "update", "delete"]
    reasons = {e["operation_index"]: e["error"] for e in answer["errors"]}
    assert "reserved" in reasons[0]
    assert "Built-in" in reasons[2]
    assert "Built-in" in reasons[4]
    assert "in use by 1 nodes" in reasons[5]
    assert "not found" in reasons[7]
    assert "Unknown operation type" in reasons[8]
    names = {t.id: t.name for t in graph_repo.list_templates()}
    assert names[BUILT_IN] == BUILT_IN.title()
    assert names["used"] == "Still used"
    assert "free" not in names


RENAMES = (
    ("create", {"name": "Mine", "template_type": "node"}),
    ("update", {"id": "used", "name": "Still used"}),
    ("update", {"id": "free", "icon": "Star", "description": " "}),
    ("update", {"id": "free", "name": "FREE"}),
    ("update", {"id": BUILT_IN, "name": "Renamed"}),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("queue_up", [True, False])
async def test_a_batch_asks_once_for_the_vectors_of_its_new_words(
    graph_repo: GraphRepository, queue_up: bool
) -> None:
    """A renamed template stayed out of semantic search until someone called the API."""
    enqueue = AsyncMock(
        return_value="t", side_effect=None if queue_up else ConnectionError("queue down")
    )
    with patch.object(queue_client, "enqueue_task", enqueue):
        answer = await batch(graph_repo, *RENAMES, settings=Settings())

    assert (answer["success"], answer["failed"]) == (4, 1)
    enqueue.assert_awaited_once()
    task = enqueue.await_args.kwargs
    assert (task["queue"], task["operation"]) == (QUEUE_LLM, "regenerate_template_embeddings")
    assert task["data"] == {"database_name": "default", "template_ids": ["used", "free"]}
    assert {t.name for t in graph_repo.list_templates()} >= {"Still used", "FREE"}


@pytest.mark.asyncio
async def test_no_vectors_are_asked_for_with_vector_search_off(graph_repo: GraphRepository) -> None:
    settings = Settings()
    settings.search.enable_vector_search = False
    with patch.object(queue_client, "enqueue_task", AsyncMock()) as enqueue:
        await batch(graph_repo, *RENAMES, settings=settings)

    enqueue.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_batch_honours_force(graph_repo: GraphRepository) -> None:
    """The documented ``force`` was ignored."""
    answer = await batch(graph_repo, ("delete", {"id": "used", "force": True}))

    assert answer["success"] == 1
    assert graph_repo.get_template("used") is None
    assert graph_repo.get_node("n1") is None


@pytest.mark.asyncio
async def test_the_agents_tools_keep_the_rules(graph_repo: GraphRepository) -> None:
    """A tool call could delete an unused built-in template and take a reserved name."""
    tools = ToolExecutorService(graph_repository=graph_repo, search_repository=MagicMock())
    graph_repo.delete_node("n2")

    reserved = await tools.execute_tool(
        "create_template", {"name": "System Person", "template_type": "node"}
    )
    untyped = await tools.execute_tool(
        "create_template", {"name": "Mine", "template_type": "banana"}
    )
    built_in = await tools.execute_tool("delete_template", {"template_id": BUILT_IN})
    used = await tools.execute_tool("delete_template", {"template_id": "used"})
    free = await tools.execute_tool("delete_template", {"template_id": "free"})

    assert (reserved["success"], reserved["code"]) == (False, "INVALID_INPUT")
    assert (untyped["success"], untyped["code"]) == (False, "INVALID_INPUT")
    assert untyped["error"] == "template_type is node or edge, not 'banana'"
    assert (built_in["success"], built_in["code"]) == (False, "BUILT_IN_TEMPLATE")
    assert (used["success"], used["code"]) == (False, "TEMPLATE_IN_USE")
    assert free["success"] is True
    assert graph_repo.get_template(BUILT_IN) is not None
