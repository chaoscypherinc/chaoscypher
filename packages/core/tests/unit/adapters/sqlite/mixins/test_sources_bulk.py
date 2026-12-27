# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""PR2a Task 4 — count + delete_all methods on SourceStorageProtocol."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine


@pytest.fixture
def adapter(tmp_path: Path) -> Generator[SqliteAdapter]:
    db_dir = tmp_path / "cc-test"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "app.db"
    engine = get_engine(str(db_path))
    SQLModel.metadata.create_all(engine, checkfirst=True)
    a = SqliteAdapter(str(db_path), database_name="test")
    a.connect()
    yield a
    a.disconnect()


def _seed(adapter: SqliteAdapter, source_id: str, database_name: str) -> None:
    adapter.create_source(
        {
            "id": source_id,
            "database_name": database_name,
            "filename": f"{source_id}.pdf",
            "filepath": f"/tmp/{source_id}.pdf",
            "file_type": "pdf",
            "file_size": 100,
            "content_hash": f"hash-{source_id}-{database_name}",
            "status": "indexed",
        }
    )


def test_count_sources_scoped_to_database(adapter: SqliteAdapter) -> None:
    _seed(adapter, "a", "test")
    _seed(adapter, "b", "test")
    _seed(adapter, "c", "other")
    assert adapter.count_sources(database_name="test") == 2
    assert adapter.count_sources(database_name="other") == 1


def test_count_sources_empty(adapter: SqliteAdapter) -> None:
    assert adapter.count_sources(database_name="test") == 0


def test_delete_all_sources_scoped_to_database(adapter: SqliteAdapter) -> None:
    _seed(adapter, "a", "test")
    _seed(adapter, "b", "test")
    _seed(adapter, "c", "other")
    deleted = adapter.delete_all_sources(database_name="test")
    assert deleted == 2
    assert adapter.count_sources(database_name="test") == 0
    assert adapter.count_sources(database_name="other") == 1


def test_delete_all_sources_empty_noop(adapter: SqliteAdapter) -> None:
    assert adapter.delete_all_sources(database_name="test") == 0


def test_list_enabled_source_ids_scoped_and_filtered(adapter: SqliteAdapter) -> None:
    """Single-column enabled-id projection: scoped to the active db, enabled only."""
    _seed(adapter, "src-on", "test")
    _seed(adapter, "src-off", "test")
    _seed(adapter, "src-other", "other-db")
    adapter.update_source_columns(
        source_id="src-off", database_name="test", updates={"enabled": False}
    )

    assert adapter.list_enabled_source_ids() == {"src-on"}


def test_list_source_scopes_is_every_source_of_the_database(adapter: SqliteAdapter) -> None:
    """Every source, switched off or not, with only what a recall picks by."""
    _seed(adapter, "doc", "test")
    _seed(adapter, "memory", "test")
    _seed(adapter, "elsewhere", "other-db")
    adapter.update_source_columns(
        source_id="memory",
        database_name="test",
        updates={
            "source_type": "memory",
            "memory_scope": "work",
            "valid_from": "2026-10-20",
            "enabled": False,
        },
    )

    rows = {r["id"]: r for r in adapter.list_source_scopes()}
    assert rows.keys() == {"doc", "memory"}
    wide = {r["id"]: r for r in adapter.list_sources()[0]}
    keys = ("id", "source_type", "memory_scope", "memory_by", "valid_from", "created_at", "enabled")
    assert rows == {sid: {k: wide[sid][k] for k in keys} for sid in rows}  # written the same way
    assert (rows["memory"]["memory_scope"], rows["memory"]["enabled"]) == ("work", False)
    assert [r["id"] for r in adapter.list_source_scopes("memory")] == ["memory"]
