# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Migration 0031: the update switches off, once, the triggers whose steps never ran before.

Until this release a workflow's tool plugins failed every run, so an old enabled trigger did
nothing. Now the steps run, and nobody may be surprised by requests or model calls.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import evict_engine
from chaoscypher_core.database.migrations.runner import downgrade_to, upgrade_to
from chaoscypher_core.services.workflows.triggers.management.service import TriggerService
from tests.unit.database.migrations.rows import insert_row


def _workflow(conn: sqlite3.Connection, name: str, *steps: tuple[str, str, list[str]]) -> None:
    """Workflow ``name`` with its trigger ``t_<name>``; a step is (kind, tool, depends_on)."""
    insert_row(conn, "workflows", id=name, database_name="default", name=name)
    for number, (kind, tool, links) in enumerate(steps, start=1):
        insert_row(
            conn,
            "workflow_steps",
            id=f"{name}_{number}",
            workflow_id=name,
            step_number=number,
            tool_type=kind,
            tool_id=tool,
            depends_on=json.dumps(links),
        )
    _trigger(conn, f"t_{name}", name)


def _trigger(conn: sqlite3.Connection, trigger_id: str, workflow: str, enabled: int = 1) -> None:
    insert_row(
        conn,
        "triggers",
        id=trigger_id,
        database_name="default",
        name=f"Private name of {trigger_id}",
        event_source="node.create",
        workflow_id=workflow,
        enabled=enabled,
    )


def _old_database(db: Path) -> None:
    """A database of the release before, with one workflow of each kind."""
    sqlite3.connect(str(db)).close()
    upgrade_to(db, "0030")
    with sqlite3.connect(str(db)) as conn:
        for tool in ("http.request", "search_nodes"):
            insert_row(conn, "system_tools", id=tool, name=tool)
        for tool, wraps in (("my_request", "http.request"), ("my_search", "search_nodes")):
            insert_row(conn, "user_tools", id=tool, name=tool, system_tool_id=wraps)
        _workflow(conn, "asks", ("system_tool", "search_nodes", []), ("system_tool", "ai.prompt", ["asks_1"]))
        _workflow(conn, "searches", ("system_tool", "search_nodes", []))
        _workflow(conn, "wraps_request", ("user_tool", "my_request", []))
        _workflow(conn, "wraps_search", ("user_tool", "my_search", []))
        _workflow(conn, "nests", ("workflow", "nests_deep", []))
        _workflow(conn, "nests_deep", ("workflow", "asks", []), ("workflow", "nests", []))
        _workflow(conn, "nests_search", ("workflow", "searches", []))
        _workflow(conn, "start_box", ("system_tool", "search_nodes", ["entry"]))
        _workflow(conn, "trigger_box", ("system_tool", "search_nodes", ["trigger-new-17665"]))
        # A lost link to a step still fails every run, so there is nothing new to stop.
        _workflow(conn, "lost_step", ("system_tool", "search_nodes", ["step-1766500000000"]))
        _workflow(conn, "empty")
        _trigger(conn, "t_was_off", "asks", enabled=0)
        _trigger(conn, "system_trigger_auto_embed_create_v1", "asks")


SWITCHED_OFF = {
    "t_asks",
    "t_wraps_request",
    "t_nests",
    "t_nests_deep",
    "t_start_box",
    "t_trigger_box",
}


def _triggers(db: Path) -> dict[str, tuple[int, int]]:
    with sqlite3.connect(str(db)) as conn:
        rows = conn.execute("SELECT id, enabled, switched_off_by_update FROM triggers").fetchall()
    return {row[0]: (row[1], row[2]) for row in rows}


@pytest.fixture
def old_db(tmp_path: Path):
    db = tmp_path / "app.db"
    _old_database(db)
    yield db
    evict_engine(db)


def test_only_triggers_with_steps_that_never_ran_are_switched_off(old_db: Path) -> None:
    with capture_logs() as logs:
        upgrade_to(old_db, "0031")

    triggers = _triggers(old_db)
    assert {t for t, state in triggers.items() if state == (0, 1)} == SWITCHED_OFF
    assert triggers["t_was_off"] == (0, 0)  # it was off already: nothing to tell
    assert {t for t, state in triggers.items() if state == (1, 0)} == {
        "t_searches",
        "t_wraps_search",
        "t_nests_search",
        "t_empty",
        "t_lost_step",
        "system_trigger_auto_embed_create_v1",  # the seed's to decide
    }
    [line] = [log for log in logs if log["event"] == "triggers_switched_off_by_update"]
    assert line["trigger_count"] == len(SWITCHED_OFF)
    assert set(line["trigger_ids"]) == SWITCHED_OFF
    assert "Private name" not in str(line)


def test_it_happens_once(old_db: Path) -> None:
    """Switched on again it stays on over later starts, and a new trigger is left alone."""
    upgrade_to(old_db, "head")
    adapter = SqliteAdapter(db_path=str(old_db), database_name="default")
    adapter.connect()
    try:
        triggers = TriggerService(adapter, "default")
        triggers.update_trigger("t_asks", {"enabled": True})
        made_later = triggers.create_trigger(
            {"name": "N", "event_source": "node.create", "workflow_id": "asks", "filters": {}}
        )
        assert triggers.get_trigger("t_nests")["switched_off_by_update"] is True
    finally:
        adapter.disconnect()

    for _ in range(2):
        upgrade_to(old_db, "head")

    assert _triggers(old_db)["t_asks"] == (1, 0)  # on, and out of the notice
    assert _triggers(old_db)[made_later] == (1, 0)


def test_nothing_is_logged_when_no_trigger_is_affected(tmp_path: Path) -> None:
    db = tmp_path / "app.db"
    sqlite3.connect(str(db)).close()
    try:
        with capture_logs() as logs:
            upgrade_to(db, "0031")
        assert not [log for log in logs if log["event"] == "triggers_switched_off_by_update"]
    finally:
        evict_engine(db)


def test_downgrade_keeps_the_triggers(old_db: Path) -> None:
    upgrade_to(old_db, "0031")
    before = set(_triggers(old_db))
    downgrade_to(old_db, "0030")
    with sqlite3.connect(str(old_db)) as conn:
        assert {row[0] for row in conn.execute("SELECT id FROM triggers")} == before
