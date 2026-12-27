# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Migration 0032 adds ``person_edits`` to nodes and edges, empty, and takes it off again."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from chaoscypher_core.adapters.sqlite.engine import evict_engine
from chaoscypher_core.database.migrations.runner import downgrade_to, upgrade_to
from tests.unit.database.migrations.rows import insert_row


_TABLES = ("graph_nodes", "graph_edges")


def _has_column(db: Path) -> list[bool]:
    with closing(sqlite3.connect(str(db))) as conn:
        return [
            "person_edits" in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for table in _TABLES
        ]


def test_0032_clears_the_orphan_flag_of_nodes_that_have_an_edge(tmp_path: Path) -> None:
    """Either end of an edge; a node with none keeps the flag, and so does a text value under it."""
    db = tmp_path / "app.db"
    sqlite3.connect(str(db)).close()
    flagged = '{"orphan": true, "note": "caf\\u00e9"}'
    try:
        upgrade_to(db, "0031")
        with closing(sqlite3.connect(str(db))) as conn:
            insert_row(conn, "graph_templates", id="t", name="t", template_type="node")
            for node, properties in {
                "from": flagged,
                "to": flagged,
                "alone": flagged,
                "text": '{"orphan": "true"}',
            }.items():
                insert_row(conn, "graph_nodes", id=node, template_id="t", properties=properties)
            for edge, target in (("e1", "to"), ("e2", "text")):
                insert_row(
                    conn,
                    "graph_edges",
                    id=edge,
                    template_id="t",
                    source_node_id="from",
                    target_node_id=target,
                )
            conn.commit()
        upgrade_to(db, "0032")
        with closing(sqlite3.connect(str(db))) as conn:
            after = {
                node: json.loads(properties)
                for node, properties in conn.execute("SELECT id, properties FROM graph_nodes")
            }
        assert after == {
            "from": {"note": "café"},
            "to": {"note": "café"},
            "alone": {"orphan": True, "note": "café"},
            "text": {"orphan": "true"},
        }
    finally:
        evict_engine(db)


def test_0032_passes_over_a_node_whose_properties_are_damaged(tmp_path: Path) -> None:
    db = tmp_path / "app.db"
    sqlite3.connect(str(db)).close()
    try:
        upgrade_to(db, "0031")
        with closing(sqlite3.connect(str(db))) as conn:
            insert_row(conn, "graph_templates", id="t", name="t", template_type="node")
            insert_row(conn, "graph_nodes", id="bad", template_id="t", properties="not json")
            insert_row(
                conn,
                "graph_edges",
                id="e",
                template_id="t",
                source_node_id="bad",
                target_node_id="bad",
            )
            conn.commit()
        upgrade_to(db, "0032")
        with closing(sqlite3.connect(str(db))) as conn:
            assert conn.execute("SELECT properties FROM graph_nodes").fetchall() == [("not json",)]
    finally:
        evict_engine(db)


def test_0032_adds_the_column_and_a_downgrade_drops_it(tmp_path: Path) -> None:
    db = tmp_path / "app.db"
    sqlite3.connect(str(db)).close()
    try:
        upgrade_to(db, "0031")
        assert _has_column(db) == [False, False]
        upgrade_to(db, "0032")
        assert _has_column(db) == [True, True]
        downgrade_to(db, "0031")
        assert _has_column(db) == [False, False]
        upgrade_to(db, "0032")
        assert _has_column(db) == [True, True]
    finally:
        evict_engine(db)
