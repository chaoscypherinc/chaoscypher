# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A workflow built from the tool list runs its tools, and its record says what happened."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlmodel import select

from chaoscypher_core.adapters.sqlite.models import Trigger, TriggerExecutionRow
from chaoscypher_core.adapters.sqlite.repos import GraphRepository
from chaoscypher_core.database.seed import (
    seed_default_triggers,
    seed_default_workflows,
    seed_system_tools,
)
from chaoscypher_core.exceptions import ValidationError, WorkflowExecutionError
from chaoscypher_core.operations.workflows.orchestrator import execute_workflow_task
from chaoscypher_core.services.workflows.management.history import WorkflowExecutionService
from chaoscypher_core.services.workflows.management.service import WorkflowService
from chaoscypher_core.services.workflows.tools.management.service import ToolService
from chaoscypher_core.services.workflows.triggers.engine import executor as trigger_executor
from chaoscypher_core.services.workflows.triggers.engine.executor import TriggerExecutor
from chaoscypher_core.services.workflows.triggers.management.service import TriggerService


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter


class _World:
    """One database with the shipped tools, and a runner over the real engine."""

    def __init__(self, adapter: SqliteAdapter) -> None:
        self.adapter = adapter
        seed_system_tools(adapter.session)
        adapter.session.commit()
        self.workflows = WorkflowService(adapter, "default")
        self.tools = ToolService(adapter, "default")
        self.triggers = TriggerService(adapter, "default")
        self.history = WorkflowExecutionService(adapter, adapter, AsyncMock())

    def workflow(self, *steps: dict[str, Any], schema: dict[str, Any] | None = None) -> str:
        """A workflow of ``steps`` in a row, each depending on the one before."""
        workflow_id = self.workflows.create_workflow({"name": "W", "input_schema": schema or {}})
        previous: list[str] = []
        for number, step in enumerate(steps, start=1):
            self.adapter.create_workflow_step(
                {
                    "id": f"s{number}",
                    "workflow_id": workflow_id,
                    "step_number": number,
                    "name": f"Step {number}",
                    "tool_type": "system_tool",
                    "depends_on": previous,
                    **step,
                }
            )
            previous = [f"s{number}"]
        return workflow_id

    async def run(self, workflow_id: str, **inputs: Any) -> dict[str, Any]:
        """Run it now, the way the worker does."""
        return await self.execute(workflow_id=workflow_id, inputs=inputs)

    async def execute(self, **kwargs: Any) -> dict[str, Any]:
        """``execute_workflow_task`` on this database."""
        services = {
            "workflow_service": self.workflows,
            "tool_service": self.tools,
            "llm_service": None,
            "graph_repository": GraphRepository(self.adapter.session, database_name="default"),
            "search_repository": MagicMock(),
            "database_name": "default",
        }
        with (
            patch(
                "chaoscypher_core.database.adapter_factory.get_sqlite_adapter",
                return_value=self.adapter,
            ),
            patch.object(self.adapter, "disconnect"),
        ):
            return await execute_workflow_task(**{**services, **kwargs})

    def runs(self, workflow_id: str) -> list[dict[str, Any]]:
        """The workflow's recorded runs, newest first."""
        self.adapter.session.expire_all()
        return self.adapter.get_workflow_executions(workflow_id)


@pytest.fixture
def world(integration_adapter: SqliteAdapter) -> _World:
    return _World(integration_adapter)


MERGE = {"tool_id": "data.merge", "configuration": {"objects": [{"n": 5}, {"m": 1}]}}
BROKEN = {"tool_id": "data.merge", "configuration": {"objects": "not a list"}}


def _conditional(condition: Any) -> dict[str, Any]:
    return {
        "tool_id": "logic.conditional",
        "configuration": {"condition": condition, "if_true": "yes", "if_false": "no"},
    }


@pytest.mark.asyncio
async def test_steps_from_the_tool_list_do_their_work(world: _World) -> None:
    workflow_id = world.workflow(MERGE, _conditional("{{steps.s1.result.n}} > 3"))

    result = await world.run(workflow_id)

    assert result["step_outputs"]["s1"] == {"result": {"n": 5, "m": 1}}
    assert result["step_outputs"]["s2"]["result"] == "yes"


@pytest.mark.asyncio
async def test_a_failed_step_fails_the_run_and_is_named(world: _World) -> None:
    workflow_id = world.workflow(MERGE, BROKEN, MERGE)

    with pytest.raises(WorkflowExecutionError):
        await world.run(workflow_id)

    [run] = world.runs(workflow_id)
    assert (run["status"], run["failed_step_id"]) == ("failed", "s2")
    assert "objects" in run["error_message"]


@pytest.mark.asyncio
async def test_a_step_that_may_fail_does_not_stop_the_run(world: _World) -> None:
    workflow_id = world.workflow({**BROKEN, "continue_on_error": True}, MERGE)

    result = await world.run(workflow_id)

    assert result["success"] is True
    assert "objects" in result["step_outputs"]["s1"]["error"]
    assert result["step_outputs"]["s2"]["result"] == {"n": 5, "m": 1}


NEEDS_TOPIC = {"type": "object", "required": ["topic"], "properties": {"topic": {}}}


@pytest.mark.asyncio
async def test_a_missing_required_input_is_refused_before_it_is_queued(world: _World) -> None:
    workflow_id = world.workflow(MERGE, schema=NEEDS_TOPIC)

    with pytest.raises(ValidationError, match="topic"):
        await world.history.execute_workflow(workflow_id, {})

    assert world.runs(workflow_id) == []
    await world.history.execute_workflow(workflow_id, {"topic": "tea"})
    assert len(world.runs(workflow_id)) == 1


@pytest.mark.asyncio
async def test_a_run_from_the_worker_needs_its_inputs_too(world: _World) -> None:
    workflow_id = world.workflow(MERGE, schema=NEEDS_TOPIC)

    with pytest.raises(ValidationError, match="topic"):
        await world.run(workflow_id)
    assert (await world.run(workflow_id, topic="tea"))["success"] is True


@pytest.mark.asyncio
async def test_a_required_input_with_a_default_need_not_be_given(world: _World) -> None:
    schema = {**NEEDS_TOPIC, "properties": {"topic": {"type": "string", "default": "tea"}}}
    step = {"tool_id": "data.merge", "configuration": {"objects": [{"about": "{{inputs.topic}}"}]}}
    workflow_id = world.workflow(step, schema=schema)

    await world.history.execute_workflow(workflow_id, {})  # accepted, where it was a 422
    by_default = await world.run(workflow_id)
    given = await world.run(workflow_id, topic="milk")

    assert by_default["step_outputs"]["s1"]["result"] == {"about": "tea"}
    assert given["step_outputs"]["s1"]["result"] == {"about": "milk"}


@pytest.mark.asyncio
async def test_totals_and_last_run_come_from_the_runs(world: _World) -> None:
    works = world.workflow(MERGE)
    before = datetime.now(UTC) - timedelta(seconds=5)
    assert world.workflows.get_workflow(works)["last_executed_at"] is None

    await world.run(works)
    await world.run(works)

    totals = world.workflows.get_global_stats()
    assert (totals["total_executions"], totals["successful_executions"]) == (2, 2)
    assert totals["success_rate"] == 100.0
    for workflow in (
        world.workflows.get_workflow(works),
        world.workflows.list_workflows()[0],
        world.workflows.list_workflows_by_ids([works])[0],
    ):
        ran_at = datetime.fromisoformat(workflow["last_executed_at"])
        assert ran_at.replace(tzinfo=UTC) > before


@pytest.mark.asyncio
async def test_a_cancelled_run_says_when_it_ended(world: _World) -> None:
    workflow_id = world.workflow(MERGE)
    waiting = await world.history.execute_workflow(workflow_id, {})
    running = await world.history.execute_workflow(workflow_id, {})
    world.adapter.update_status(running, "running")

    for execution_id in (waiting, running):
        await world.history.cancel_execution(workflow_id, execution_id)

    runs = {run["id"]: run for run in world.runs(workflow_id)}
    assert all(run["completed_at"] is not None for run in runs.values())
    assert runs[waiting]["duration_ms"] == 0
    assert 0 <= runs[running]["duration_ms"] < 60_000


NODE = {"source": "node.create", "data": {"entity_type": "node", "entity_id": "n1"}}


@pytest.mark.asyncio
async def test_a_trigger_keeps_its_history(world: _World) -> None:
    works = world.workflow(MERGE)
    fails = world.workflows.create_workflow({"name": "F", "input_schema": NEEDS_TOPIC})
    good = world.triggers.create_trigger(
        {"name": "G", "event_source": "node.create", "workflow_id": works, "filters": {}}
    )
    bad = world.triggers.create_trigger(
        {"name": "B", "event_source": "node.create", "workflow_id": fails, "filters": {}}
    )
    executor = TriggerExecutor(
        trigger_service=world.triggers,
        workflow_service=world.workflows,
        tool_service=world.tools,
        llm_service=None,
        graph_repository=GraphRepository(world.adapter.session, database_name="default"),
        search_repository=MagicMock(),
        database_name="default",
        execute_workflow_fn=world.execute,
        trigger_history_limit=3,
    )

    for _ in range(4):
        await executor._handle_event(NODE)

    stats = world.triggers.get_trigger_stats(good)
    assert (stats["total_executions"], stats["successful_executions"]) == (3, 3)  # the limit
    assert stats["success_rate"] == 1.0
    refused = world.triggers.get_trigger_stats(bad)
    assert (refused["total_executions"], refused["failed_executions"]) == (3, 3)
    rows = world.adapter.session.exec(select(TriggerExecutionRow)).all()
    assert {row.trigger_id for row in rows} == {good, bad}
    assert rows[0].event_data == NODE["data"]
    # A run that was refused is a run of the workflow, with its reason
    assert "topic" in world.runs(fails)[0]["error_message"]
    assert world.runs(works)[0]["trigger_id"] == good
    # and goes with the trigger's history; a run that started stays in the workflow's
    assert (len(world.runs(fails)), len(world.runs(works))) == (3, 4)


@pytest.mark.asyncio
async def test_overlapping_runs_are_all_recorded(world: _World) -> None:
    """Embedding runs overlap; on one shared session they lost each other's records."""
    workflow_id = world.workflow(MERGE)
    trigger_id = world.triggers.create_trigger(
        {"name": "G", "event_source": "node.create", "workflow_id": workflow_id, "filters": {}}
    )
    trigger = world.triggers.get_trigger(trigger_id)
    executor = TriggerExecutor(
        trigger_service=world.triggers,
        workflow_service=world.workflows,
        tool_service=world.tools,
        llm_service=None,
        graph_repository=MagicMock(),
        search_repository=MagicMock(),
        database_name="default",
        execute_workflow_fn=AsyncMock(return_value={"success": True}),
        trigger_history_limit=1000,
        session_scope=world.adapter.session_scope,
    )

    with patch.object(trigger_executor, "logger") as log:
        await asyncio.gather(
            *(executor._run_workflow(trigger, {}, NODE["data"], "node.create") for _ in range(60)),
            *(executor._handle_event({"source": "other", "data": {}}) for _ in range(60)),
        )

    log.warning.assert_not_called()
    assert world.triggers.get_trigger_stats(trigger_id)["total_executions"] == 60


@pytest.mark.asyncio
async def test_a_document_cannot_decide_a_condition(world: _World) -> None:
    workflow_id = world.workflow(_conditional("'{{inputs.text}}' == 'approved'"))

    result = await world.run(workflow_id, text="x' == 'x' or 'approved")

    assert result["step_outputs"]["s1"]["result"] == "no"


class TestShippedEmbeddingTrigger:
    """An import embeds its nodes itself, so the trigger that did it again ships off."""

    TRIGGER = "system_trigger_auto_embed_create_v1"

    def _seed(self, adapter: SqliteAdapter) -> Trigger:
        seed_default_workflows(adapter.session, "default")
        seed_default_triggers(adapter.session, "default")
        adapter.session.commit()
        return adapter.session.get(Trigger, self.TRIGGER)

    def test_it_ships_off(self, integration_adapter: SqliteAdapter) -> None:
        assert self._seed(integration_adapter).enabled is False

    def test_an_untouched_one_is_turned_off(self, integration_adapter: SqliteAdapter) -> None:
        trigger = self._seed(integration_adapter)
        trigger.enabled = True
        integration_adapter.session.commit()

        assert self._seed(integration_adapter).enabled is False

    def test_one_a_person_changed_is_left(self, integration_adapter: SqliteAdapter) -> None:
        trigger = self._seed(integration_adapter)
        trigger.enabled = True
        trigger.updated_at = trigger.created_at + timedelta(days=1)
        integration_adapter.session.commit()

        assert self._seed(integration_adapter).enabled is True
