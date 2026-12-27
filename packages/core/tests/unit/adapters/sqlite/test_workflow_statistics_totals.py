# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for WorkflowsMixin.get_workflow_statistics_totals.

One aggregate SELECT counts the recorded runs of all workflows in a
database — these tests pin the counts, database scoping, and the
all-zero empty case (the dashboard's 2-second poll path).
"""

from __future__ import annotations

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter


def _workflow(adapter: SqliteAdapter, workflow_id: str, database: str, *statuses: str) -> None:
    """One workflow with a recorded run per status."""
    adapter.create_workflow(
        {"id": workflow_id, "database_name": database, "name": workflow_id, "input_schema": {}}
    )
    for number, status in enumerate(statuses):
        adapter.create_execution(
            {
                "id": f"{workflow_id}-{number}",
                "workflow_id": workflow_id,
                "triggered_by": "manual",
                "inputs": {},
                "status": status,
            }
        )


def test_totals_count_the_runs_of_one_database(sqlite_adapter: SqliteAdapter) -> None:
    """Every run counts, a running one in the total alone; other databases do not."""
    _workflow(sqlite_adapter, "w1", "default", "completed", "completed", "failed")
    _workflow(sqlite_adapter, "w2", "default", "cancelled", "running")
    _workflow(sqlite_adapter, "w3", "default")
    _workflow(sqlite_adapter, "w4", "other", "completed")

    assert sqlite_adapter.get_workflow_statistics_totals(database_name="default") == {
        "total_executions": 5,
        "successful_executions": 2,
        "failed_executions": 1,
        "cancelled_executions": 1,
    }


def test_totals_empty_database_all_zero(sqlite_adapter: SqliteAdapter) -> None:
    """No workflows / no statistics rows yields all-zero totals."""
    totals = sqlite_adapter.get_workflow_statistics_totals(database_name="default")

    assert totals == {
        "total_executions": 0,
        "successful_executions": 0,
        "failed_executions": 0,
        "cancelled_executions": 0,
    }
