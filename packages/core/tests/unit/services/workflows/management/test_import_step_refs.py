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
from chaoscypher_core.services.workflows.engine.validator import WorkflowValidator
from chaoscypher_core.services.workflows.management.io import WorkflowPortabilityService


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
