# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Duplicate and export→import keep a workflow's step references working.

Import mints a new id for every step. A step's ``depends_on`` and its
``{{steps.<id>...}}`` references name its siblings by id, so they must move
to the new ids too; before, they kept the originals and every copied DAG
workflow failed validation.
"""

from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.services.workflows.engine.validator import WorkflowValidator
from chaoscypher_core.services.workflows.management.io import WorkflowPortabilityService
from chaoscypher_core.services.workflows.management.step import WorkflowStepsService


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_path = tmp_path / "app.db"
    SQLModel.metadata.create_all(get_engine(str(db_path)), checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="default")
    a.connect()
    yield a
    a.disconnect()


def _step(step_id: str, number: int, **extra: Any) -> dict[str, Any]:
    return {
        "id": step_id,
        "step_number": number,
        "name": f"step {number}",
        "tool_type": "system",
        "tool_id": "noop",
        **extra,
    }


def _dag_payload() -> dict[str, Any]:
    return {
        "version": "1.0",
        "exported_at": datetime.now(UTC).isoformat(),
        "workflow": {"name": "DAG", "input_schema": {}, "output_schema": {}},
        "steps": [
            _step("fetch", 1),
            _step(
                "summarise",
                2,
                depends_on=["fetch"],
                configuration={"text": "{{ steps.fetch.output.text }}", "keep": ["{{inputs.x}}"]},
            ),
        ],
    }


def _steps_by_number(adapter: SqliteAdapter, workflow_id: str) -> list[dict[str, Any]]:
    return sorted(adapter.get_workflow_steps(workflow_id), key=lambda s: s["step_number"])


def test_import_then_duplicate_moves_step_references_to_the_new_ids(
    adapter: SqliteAdapter,
) -> None:
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    first = svc.import_workflow(_dag_payload())["workflow_id"]
    # Duplicate, the way the API does it: export, then import with rename.
    copy = svc.import_workflow(svc.export_workflow(first), on_duplicate="rename")["workflow_id"]

    for workflow_id in (first, copy):
        fetch, summarise = _steps_by_number(adapter, workflow_id)
        assert summarise["depends_on"] == [fetch["id"]]
        assert summarise["configuration"] == {
            "text": "{{ steps." + fetch["id"] + ".output.text }}",
            "keep": ["{{inputs.x}}"],
        }
        assert WorkflowValidator.validate_dependencies({"steps": [fetch, summarise]}) == []

    first_ids = {s["id"] for s in _steps_by_number(adapter, first)}
    assert first_ids.isdisjoint(s["id"] for s in _steps_by_number(adapter, copy))


# --- 2026-12-21 section audit: what import accepts and what a copy is ---------


def _workflow_row(adapter: SqliteAdapter, name: str) -> str:
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    payload = _dag_payload()
    payload["workflow"]["name"] = name
    return svc.import_workflow(payload)["workflow_id"]


class _Tools:
    """The tool service import asks: one system tool, no user tools."""

    def list_system_tools(self) -> list[dict[str, Any]]:
        return [{"id": "noop"}]

    def list_user_tools(self) -> list[dict[str, Any]]:
        return []


def test_a_nested_workflow_step_is_checked_against_workflows_not_tools(
    adapter: SqliteAdapter,
) -> None:
    """A ``workflow`` step's tool_id is a workflow id; import called it a missing tool."""
    child = _workflow_row(adapter, "Child")
    svc = WorkflowPortabilityService(
        repository=adapter, tool_service=_Tools(), database_name="default"
    )
    parent = {
        "version": "1.0",
        "workflow": {"name": "Parent", "input_schema": {}, "output_schema": {}},
        "steps": [_step("run-child", 1, tool_type="workflow", tool_id=child)],
    }
    parent_id = svc.import_workflow(parent)["workflow_id"]
    # Duplicate (export, import with rename) goes down the same path.
    assert svc.import_workflow(svc.export_workflow(parent_id), on_duplicate="rename")["workflow_id"]

    parent["workflow"]["name"] = "Orphan"
    parent["steps"] = [_step("run-child", 1, tool_type="workflow", tool_id="no-such-workflow")]
    with pytest.raises(ValidationError, match="Nested workflow not found"):
        svc.import_workflow(parent)
    parent["steps"] = [_step("s", 1, tool_id="no-such-tool")]
    with pytest.raises(ValidationError, match="Tool not found"):
        svc.import_workflow(parent)


def test_an_imported_copy_is_never_a_system_workflow(adapter: SqliteAdapter) -> None:
    """``is_system`` rode the file in, and the copy's steps could then not be edited."""
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    payload = _dag_payload()
    payload["workflow"]["is_system"] = True
    workflow_id = svc.import_workflow(payload)["workflow_id"]
    assert adapter.get_workflow(workflow_id)["is_system"] is False
    WorkflowStepsService(adapter).create_step(
        workflow_id, {"name": "more", "tool_type": "system_tool", "tool_id": "noop"}
    )


@pytest.mark.parametrize("missing", ["step_number", "name", "tool_type", "tool_id"])
def test_a_step_missing_a_required_field_is_a_validation_error(
    adapter: SqliteAdapter, missing: str
) -> None:
    """Was a raw KeyError (a 500) from the middle of the write."""
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    payload = _dag_payload()
    del payload["steps"][0][missing]
    with pytest.raises(ValidationError, match=missing):
        svc.import_workflow(payload)
    assert adapter.list_workflows(database_name="default") == []


def test_steps_that_are_not_a_list_of_objects_are_a_validation_error(
    adapter: SqliteAdapter,
) -> None:
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    payload = _dag_payload()
    payload["steps"] = "abc"
    with pytest.raises(ValidationError, match="list of step objects"):
        svc.import_workflow(payload)


def test_an_unknown_on_duplicate_is_named_not_retried(adapter: SqliteAdapter) -> None:
    """Fell through every branch and, ten retries later, blamed "name collisions"."""
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    # Refused whether or not the name is taken.
    with pytest.raises(ValidationError, match="on_duplicate"):
        svc.import_workflow(_dag_payload(), on_duplicate="overwrite")
    svc.import_workflow(_dag_payload())
    with pytest.raises(ValidationError, match="on_duplicate"):
        svc.import_workflow(_dag_payload(), on_duplicate="overwrite")


def test_deleting_a_step_drops_it_from_its_siblings_depends_on(adapter: SqliteAdapter) -> None:
    """The dangling id failed every later run with "references unknown step"."""
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    workflow_id = svc.import_workflow(_dag_payload())["workflow_id"]
    fetch, summarise = _steps_by_number(adapter, workflow_id)

    WorkflowStepsService(adapter).delete_step(workflow_id, fetch["id"])

    (left,) = adapter.get_workflow_steps(workflow_id)
    assert left["id"] == summarise["id"]
    assert left["depends_on"] == []
    assert WorkflowValidator.validate_dependencies({"steps": [left]}) == []


def test_reorder_rejects_a_step_named_twice(adapter: SqliteAdapter) -> None:
    """Sets compared equal, so [b, a, b] numbered b 3 and left no step 1."""
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    workflow_id = svc.import_workflow(_dag_payload())["workflow_id"]
    fetch, summarise = _steps_by_number(adapter, workflow_id)
    steps = WorkflowStepsService(adapter)

    with pytest.raises(ValidationError, match="Duplicate step IDs"):
        steps.reorder_steps(workflow_id, [summarise["id"], fetch["id"], summarise["id"]])
    assert [s["id"] for s in _steps_by_number(adapter, workflow_id)] == [
        fetch["id"],
        summarise["id"],
    ]
    steps.reorder_steps(workflow_id, [summarise["id"], fetch["id"]])
    assert [s["id"] for s in _steps_by_number(adapter, workflow_id)] == [
        summarise["id"],
        fetch["id"],
    ]


@pytest.mark.parametrize(
    ("where", "field", "value"),
    [
        ("payload", "workflow", "abc"),
        ("workflow", "name", 7),
        ("workflow", "input_schema", None),
        ("workflow", "input_schema", []),
        ("workflow", "output_schema", "abc"),
        ("step", "step_number", "1"),
        ("step", "step_number", True),
        ("step", "name", None),
        ("step", "tool_type", 1),
        ("step", "tool_id", None),
        ("step", "id", 5),
        ("step", "id", "summarise"),  # the other step's id
        ("step", "configuration", "abc"),
        ("step", "depends_on", "fetch"),
        ("step", "depends_on", [1]),
    ],
)
def test_import_refuses_a_wrong_shape_and_stores_nothing(
    adapter: SqliteAdapter, where: str, field: str, value: Any
) -> None:
    """Each was a 500 from the middle of the write, or a row that could not be read back."""
    payload = _dag_payload()
    target = {"payload": payload, "workflow": payload["workflow"], "step": payload["steps"][0]}
    target[where][field] = value
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")

    with pytest.raises(ValidationError, match=field if value != "summarise" else "used twice"):
        svc.import_workflow(payload)
    assert adapter.list_workflows(database_name="default") == []


def test_import_reads_a_null_as_left_out_where_the_field_is_optional(
    adapter: SqliteAdapter,
) -> None:
    payload = _dag_payload()
    payload["workflow"]["output_schema"] = None
    payload["steps"] = [_step("a", 1, id=None, configuration=None, depends_on=None)]
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")

    workflow_id = svc.import_workflow(payload)["workflow_id"]

    (step,) = adapter.get_workflow_steps(workflow_id)
    assert (step["configuration"], step["depends_on"]) == ({}, [])


def test_a_failed_sibling_update_undoes_the_step_delete(
    adapter: SqliteAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise the sibling keeps an id that no longer exists, and every run fails."""
    svc = WorkflowPortabilityService(repository=adapter, database_name="default")
    workflow_id = svc.import_workflow(_dag_payload())["workflow_id"]
    before = _steps_by_number(adapter, workflow_id)

    def fail(*_args: Any) -> None:
        msg = "disk full"
        raise RuntimeError(msg)

    monkeypatch.setattr(adapter, "update_workflow_step", fail)
    with pytest.raises(RuntimeError, match="disk full"):
        WorkflowStepsService(adapter).delete_step(workflow_id, before[0]["id"])

    assert _steps_by_number(adapter, workflow_id) == before
