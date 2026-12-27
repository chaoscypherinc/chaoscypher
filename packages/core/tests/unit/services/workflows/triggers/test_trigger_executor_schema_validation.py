# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for TriggerExecutor input_schema validation of merged inputs."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.services.workflows.triggers.engine.executor import TriggerExecutor


def _executor(workflow_service: MagicMock, execute_fn: AsyncMock) -> TriggerExecutor:
    return TriggerExecutor(
        trigger_service=MagicMock(),
        workflow_service=workflow_service,
        tool_service=MagicMock(),
        llm_service=MagicMock(),
        graph_repository=MagicMock(),
        search_repository=MagicMock(),
        database_name="test_db",
        execute_workflow_fn=execute_fn,
    )


@pytest.mark.asyncio
async def test_invalid_merged_inputs_skip_dispatch_and_record_failure() -> None:
    """When merged_inputs violate workflow.input_schema, executor must NOT call
    execute_workflow_fn, must record a failed stats row, and must not raise.
    """
    workflow_service = MagicMock()
    workflow_service.get_workflow.return_value = {
        "id": "wf-1",
        "name": "Needs integer foo",
        "input_schema": {
            "type": "object",
            "properties": {"foo": {"type": "integer"}},
            "required": ["foo"],
        },
    }
    execute_fn = AsyncMock()

    executor = _executor(workflow_service, execute_fn)

    trigger = {
        "id": "t-1",
        "name": "Bad trigger",
        "workflow_id": "wf-1",
        "workflow_inputs": {"foo": "not-an-integer"},
    }

    await executor._dispatch_trigger_workflow(
        trigger=trigger,
        event_data={"foo": 42},  # valid event data
        event_source="node.created",
        is_auto_embed=False,
    )

    # execute_workflow_fn must NOT be called — inputs invalid
    execute_fn.assert_not_called()
    # A failure stats row must be recorded
    assert _errors(executor) == [
        "input_schema validation failed: 'not-an-integer' is not of type 'integer'"
    ]


@pytest.mark.asyncio
async def test_valid_merged_inputs_proceed_to_dispatch() -> None:
    workflow_service = MagicMock()
    workflow_service.get_workflow.return_value = {
        "id": "wf-1",
        "name": "OK",
        "input_schema": {
            "type": "object",
            "properties": {"foo": {"type": "integer"}},
        },
    }
    execute_fn = AsyncMock(return_value={"execution_id": "exec-1"})

    executor = _executor(workflow_service, execute_fn)

    trigger = {
        "id": "t-2",
        "name": "Good trigger",
        "workflow_id": "wf-1",
        "workflow_inputs": None,
    }

    await executor._dispatch_trigger_workflow(
        trigger=trigger,
        event_data={"foo": 42},
        event_source="node.created",
        is_auto_embed=False,
    )

    execute_fn.assert_called_once()


@pytest.mark.asyncio
async def test_a_required_input_with_a_default_does_not_stop_the_run() -> None:
    """The run gives the step the default, so the event need not hold it."""
    workflow_service = MagicMock()
    workflow_service.get_workflow.return_value = {
        "id": "wf-1",
        "name": "Default foo",
        "input_schema": {
            "type": "object",
            "properties": {"foo": {"type": "integer", "default": 3}},
            "required": ["foo"],
        },
    }
    execute_fn = AsyncMock(return_value={"execution_id": "exec-1"})
    executor = _executor(workflow_service, execute_fn)

    await executor._dispatch_trigger_workflow(
        trigger=_TRIGGER, event_data={}, event_source="node.create", is_auto_embed=False
    )

    execute_fn.assert_called_once()
    assert _errors(executor) == [None]


@pytest.mark.asyncio
async def test_missing_input_schema_passes_through() -> None:
    """Workflows without input_schema behave as before (no validation gate)."""
    workflow_service = MagicMock()
    workflow_service.get_workflow.return_value = {"id": "wf-1", "name": "No schema"}
    execute_fn = AsyncMock(return_value={"execution_id": "e"})

    executor = _executor(workflow_service, execute_fn)

    await executor._dispatch_trigger_workflow(
        trigger={"id": "t-3", "name": "T", "workflow_id": "wf-1", "workflow_inputs": {}},
        event_data={"x": 1},
        event_source="src",
        is_auto_embed=False,
    )
    execute_fn.assert_called_once()


def _errors(executor: TriggerExecutor) -> list[str | None]:
    """The outcome of each run recorded in the trigger's history (None: it succeeded)."""
    calls = executor.trigger_service.record_execution.call_args_list
    return [call.kwargs["error"] for call in calls]


_TRIGGER = {"id": "t-9", "name": "T", "workflow_id": "wf-1", "workflow_inputs": None}


@pytest.mark.asyncio
async def test_a_run_that_reports_failure_is_recorded_as_a_failure() -> None:
    """A cancelled run returns ``success: False`` without raising; it was counted a success."""
    workflow_service = MagicMock()
    workflow_service.get_workflow.return_value = {"id": "wf-1", "name": "W"}
    execute_fn = AsyncMock(
        return_value={"execution_id": "exec-1", "success": False, "error": "cancelled"}
    )
    executor = _executor(workflow_service, execute_fn)

    await executor._dispatch_trigger_workflow(
        trigger=_TRIGGER, event_data={}, event_source="node.create", is_auto_embed=False
    )

    assert _errors(executor) == ["cancelled"]


@pytest.mark.asyncio
async def test_a_run_with_no_success_key_still_counts_as_a_success() -> None:
    workflow_service = MagicMock()
    workflow_service.get_workflow.return_value = {"id": "wf-1", "name": "W"}
    executor = _executor(workflow_service, AsyncMock(return_value={"execution_id": "exec-1"}))

    await executor._dispatch_trigger_workflow(
        trigger=_TRIGGER, event_data={}, event_source="node.create", is_auto_embed=False
    )

    assert _errors(executor) == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("schema", "words"),
    [
        ({"type": "no-such-type"}, "no-such-type"),
        ({"$ref": "http://127.0.0.1:9/schema.json"}, "is not in it"),
        ({"$ref": "#"}, "refers to itself"),
    ],
)
async def test_an_invalid_input_schema_skips_dispatch_and_records_a_failure(
    schema: dict[str, str], words: str
) -> None:
    """A schema at fault escaped with no stats row, and stopped the triggers after it."""
    workflow_service = MagicMock()
    workflow_service.get_workflow.return_value = {
        "id": "wf-1",
        "name": "Broken schema",
        "input_schema": schema,
    }
    execute_fn = AsyncMock(return_value={"execution_id": "exec-1"})
    executor = _executor(workflow_service, execute_fn)

    await executor._dispatch_trigger_workflow(
        trigger=_TRIGGER, event_data={"foo": 1}, event_source="node.create", is_auto_embed=False
    )

    execute_fn.assert_not_called()
    [error] = _errors(executor)
    assert words in error
