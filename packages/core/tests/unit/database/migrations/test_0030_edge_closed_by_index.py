# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Migration 0030: ``graph_edges (database_name, closed_by_source_id)`` is indexed.

Releasing a source reopens the edges it closed, filtered on exactly those two
columns; before 0030 the lookup scanned every edge of the database. Pins the
index's shape, that SQLite's planner uses it for the release lookup, and that
the downgrade removes it.
"""

from __future__ import annotations

import importlib
import sqlite3
from pathlib import Path

from chaoscypher_core.adapters.sqlite.engine import evict_engine
from chaoscypher_core.adapters.sqlite.models import GraphEdge
from chaoscypher_core.database.migrations.runner import downgrade_to, upgrade_to


_MIGRATION = importlib.import_module(
    "chaoscypher_core.database.migrations.versions.0030_edge_closed_by_index"
)
_INDEX: str = _MIGRATION.INDEX_NAME
# The release lookup (``edges_closed_by`` / ``reopen_edges_closed_by``), as SQL.
_RELEASE_LOOKUP = "SELECT id FROM graph_edges WHERE database_name = ? AND closed_by_source_id = ?"


def _index_columns(db: Path) -> list[str] | None:
    """The indexed columns of the 0030 index in order, or None when it is absent."""
    conn = sqlite3.connect(str(db))
    try:
        names = {row[1] for row in conn.execute("PRAGMA index_list(graph_edges)").fetchall()}
        if _INDEX not in names:
            return None
        return [row[2] for row in conn.execute(f"PRAGMA index_info({_INDEX})").fetchall()]
    finally:
        conn.close()


def _plan(db: Path, query: str = _RELEASE_LOOKUP, params: tuple[str, ...] = ("d", "s1")) -> str:
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute(f"EXPLAIN QUERY PLAN {query}", params).fetchall()
    finally:
        conn.close()
    return " ".join(str(row[-1]) for row in rows)


def test_the_model_declares_the_index_the_migration_creates() -> None:
    (declared,) = [ix for ix in GraphEdge.__table__.indexes if ix.name == _INDEX]
    assert [c.name for c in declared.columns] == list(_MIGRATION.INDEX_COLUMNS)
    assert str(declared.dialect_options["sqlite"]["where"]) == _MIGRATION.INDEX_WHERE


def test_0030_indexes_the_release_lookup(tmp_path: Path) -> None:
    db = tmp_path / "app.db"
    sqlite3.connect(str(db)).close()
    try:
        upgrade_to(db, "0029")
        assert _index_columns(db) is None
        assert _INDEX not in _plan(db)
        all_edges = ("SELECT id FROM graph_edges WHERE database_name = ?", ("d",))
        plan_for_all_edges = _plan(db, *all_edges)

        upgrade_to(db, "0030")

        assert _index_columns(db) == ["database_name", "closed_by_source_id"]
        assert f"USING INDEX {_INDEX}" in _plan(db)
        # A full index would be picked here too, and put the closed edges last.
        assert _plan(db, *all_edges) == plan_for_all_edges
    finally:
        evict_engine(db)


def test_0030_downgrade_drops_the_index(tmp_path: Path) -> None:
    db = tmp_path / "app.db"
    sqlite3.connect(str(db)).close()
    try:
        upgrade_to(db, "0030")
        downgrade_to(db, "0029")
        assert _index_columns(db) is None
        upgrade_to(db, "0030")
        assert _index_columns(db) == ["database_name", "closed_by_source_id"]
    finally:
        evict_engine(db)
