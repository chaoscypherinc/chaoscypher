# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Both big resets on a real database: whole or not at all, under other open connections."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest

from chaoscypher_core import app_config
from chaoscypher_core.adapters.sqlite.engine import dispose_all_engines, get_engine
from chaoscypher_core.app_config import Settings
from chaoscypher_core.database.adapter_factory import get_sqlite_adapter
from chaoscypher_core.database.engine import get_db_path, init_database
from chaoscypher_core.repo_factories import get_search_repository
from chaoscypher_core.repo_factories.search_factory import invalidate_search_repository
from chaoscypher_core.services.reset.operations import ResetOperations
from chaoscypher_core.services.sources.orphan_files import cleanup_orphan_source_files


if TYPE_CHECKING:
    from collections.abc import Iterator

DB = "db1"


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A seeded database with one node and one page in the search index."""
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path))
    before = app_config.get_settings()
    settings = Settings()
    settings.paths.data_dir = str(tmp_path)
    app_config.set_settings(settings)
    invalidate_search_repository()
    init_database(DB)
    get_search_repository(DB)
    path = get_db_path(DB)
    assert path.is_relative_to(tmp_path)
    with get_engine(path).begin() as conn:
        template = conn.exec_driver_sql(
            "SELECT id FROM graph_templates WHERE template_type = 'node' LIMIT 1"
        ).scalar_one()
        conn.exec_driver_sql(
            "INSERT INTO graph_nodes (id, database_name, graph_name, template_id, label, properties, "
            "created_at, updated_at) VALUES ('n1', ?, 'knowledge', ?, 'Alice', '{}', '2026-01-01', '2026-01-01')",
            (DB, template),
        )
        conn.exec_driver_sql(
            "INSERT INTO fulltext_content (node_id, label, searchable_text) "
            "VALUES ('n1', 'Alice', 'Alice')"
        )
    yield path
    dispose_all_engines()
    invalidate_search_repository()
    app_config.set_settings(before)


def _count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _vector_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE sql LIKE '%USING vec0(%'")
    return {name for (name,) in rows}


def _inode(path: Path) -> int:
    return path.stat().st_ino


def _operations() -> ResetOperations:
    return ResetOperations(DB, MagicMock())


async def _reset(kind: str) -> dict[str, Any]:
    operations = _operations()
    if kind == "source_processing":
        return operations.reset_source_processing_history()
    if kind == "knowledge":
        return await operations.reset_knowledge_base()
    return await operations.reset_all()


def _source_folders(live: Path, source_id: str) -> list[Path]:
    """Where a source's files are: the upload, its page images, the text an old version kept."""
    data_dir = live.parent.parent.parent
    return [
        live.parent / "sources" / source_id,
        live.parent / "images" / source_id,
        data_dir / "sources" / source_id,
    ]


def _upload(live: Path, source_id: str) -> list[Path]:
    """Upload a file as the app does, with the files that indexing makes of it."""
    adapter = get_sqlite_adapter(database_name=DB)
    try:
        adapter.upload_source(
            source_id=source_id,
            database_name=DB,
            filename="report.pdf",
            file_content=b"private",
            staging_dir=str(live.parent / "sources"),
        )
    finally:
        adapter.disconnect()
    folders = _source_folders(live, source_id)
    for folder, name in zip(folders[1:], ("page_1.png", "original.txt"), strict=True):
        folder.mkdir(parents=True)
        (folder / name).write_bytes(b"private")
    return folders


def _sources_left(live: Path) -> int:
    with sqlite3.connect(str(live)) as conn:
        return _count(conn, "sources")


every_reset = pytest.mark.parametrize("kind", ["source_processing", "knowledge", "all"])


@every_reset
@pytest.mark.asyncio
async def test_a_reset_deletes_the_files_of_its_sources(live: Path, kind: str) -> None:
    """They stayed on the disk after the person had reset everything."""
    folders = _upload(live, "s1") + _upload(live, "s2")

    result = await _reset(kind)

    assert _sources_left(live) == 0
    assert [folder for folder in folders if folder.exists()] == []
    assert result["uploads_deleted"] == 2
    assert result["uploads_left"] == 0
    assert result["old_texts_deleted"] == 2


@pytest.mark.asyncio
async def test_a_reset_that_cannot_list_the_sources_says_files_may_remain(live: Path) -> None:
    """It said the files of 0 sources were deleted, as if there had been none."""
    folders = _upload(live, "s1")
    with patch(
        "chaoscypher_core.adapters.sqlite.adapter.SqliteAdapter.list_source_ids",
        side_effect=RuntimeError("malformed"),
    ):
        result = await _reset("all")
    assert result["uploads_deleted"] is None
    assert result["uploads_left"] is None
    assert "could not be looked up" in result["action"]
    assert [folder for folder in folders if not folder.exists()] == []


@every_reset
@pytest.mark.asyncio
async def test_a_reset_deletes_no_file_that_is_not_its_sources(live: Path, kind: str) -> None:
    """An upload under way, other databases, backups and a file read in place all stay."""
    _upload(live, "s1")
    data_dir = live.parent.parent.parent
    in_place = data_dir / "mcp" / "notes.md"
    others = [
        live.parent / "sources" / "being-uploaded" / "a.txt",
        live.parent / "sources" / "loose.txt",
        live.parent / "uploads" / "x.upload",
        live.parent / "backups" / "app-1.db",
        # A database folder copied by hand has the same ids, and the text is shared.
        live.parent.parent / "db2" / "sources" / "s1" / "a.txt",
        data_dir / "sources" / "s1" / "original.txt",
        data_dir / "backups" / "db1.db",
        data_dir / "sources" / "of-another-database" / "original.txt",
        in_place,
    ]
    for file in others:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("keep")
    _upload(live, "read-in-place")
    with get_engine(live).begin() as conn:
        conn.exec_driver_sql(
            "UPDATE sources SET filepath = ? WHERE id = 'read-in-place'", (str(in_place),)
        )

    await _reset(kind)

    assert [file for file in others if not file.exists()] == []


@every_reset
@pytest.mark.asyncio
async def test_a_reset_never_follows_a_link_or_a_path_out(live: Path, kind: str) -> None:
    outside = live.parent.parent.parent / "elsewhere"
    outside.mkdir()
    (outside / "diary.txt").write_text("keep")
    linked = _upload(live, "linked")
    for folder in linked:
        shutil.rmtree(folder)
        folder.symlink_to(outside, target_is_directory=True)
    inner = _upload(live, "link-inside")[0]
    (inner / "link").symlink_to(outside, target_is_directory=True)
    _upload(live, "climbs")
    with get_engine(live).begin() as conn:
        conn.exec_driver_sql(
            "UPDATE sources SET id = '../../../elsewhere' WHERE id = 'climbs'",
        )

    result = await _reset(kind)

    assert (outside / "diary.txt").read_text() == "keep"
    # The links themselves go; the id that climbs out is refused.
    assert [folder for folder in linked if folder.is_symlink()] == []
    assert not inner.exists()
    assert result["uploads_left"] == 1


@pytest.mark.parametrize(
    ("kind", "broken"),
    [
        (
            "source_processing",
            "chaoscypher_core.services.reset.data_reset.delete_every_source",
        ),
        (
            "knowledge",
            "chaoscypher_core.adapters.sqlite.repos.search.SearchRepository.clear_all_indices",
        ),
        ("all", "chaoscypher_core.services.reset.database_reset.restore_database"),
    ],
)
@pytest.mark.asyncio
async def test_a_reset_that_fails_keeps_the_rows_and_their_files(
    live: Path, kind: str, broken: str
) -> None:
    folders = _upload(live, "s1")
    with patch(broken, side_effect=RuntimeError("boom")), pytest.raises(RuntimeError, match="boom"):
        await _reset(kind)
    assert _sources_left(live) == 1
    assert [folder for folder in folders if not folder.exists()] == []


@every_reset
@pytest.mark.asyncio
async def test_files_a_reset_could_not_delete_are_swept_later(live: Path, kind: str) -> None:
    """The rows are gone by then, so the reset stands; the worker's sweep takes all three folders."""
    folders = _upload(live, "s1")
    images = folders[1]
    real = shutil.rmtree

    def images_are_busy(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == images:
            raise OSError("busy")
        real(path, *args, **kwargs)

    with patch("shutil.rmtree", side_effect=images_are_busy):
        result = await _reset(kind)

    assert _sources_left(live) == 0
    assert result["uploads_deleted"] == 0
    assert result["uploads_left"] == 1
    assert images.exists()

    adapter = get_sqlite_adapter(database_name=DB)
    try:
        swept = cleanup_orphan_source_files(
            staging_dir=live.parent / "sources",
            data_dir=live.parent.parent.parent,
            adapter=adapter,
            database_name=DB,
            retention_seconds=0,
        )
    finally:
        adapter.disconnect()
    assert swept == 1
    assert [folder for folder in folders if folder.exists()] == []


@pytest.mark.asyncio
async def test_reset_all_empties_the_file_other_processes_have_open(live: Path) -> None:
    """The file was deleted: an open connection went on reading, and writing, the old one."""
    other = sqlite3.connect(str(live))
    inode = _inode(live)
    try:
        assert _count(other, "graph_nodes") == 1
        vector_tables = _vector_tables(other)
        result = await _operations().reset_all()

        assert _inode(live) == inode
        assert _count(other, "graph_nodes") == 0
        assert _count(other, "graph_templates") > 0
        # Another process's search repository does not make its tables again.
        assert _count(other, "fulltext_content") == 0
        # (the vector tables need an extension this plain connection has not loaded)
        assert _vector_tables(other) == vector_tables != set()
        assert result["workflows_created"] > 0
    finally:
        other.close()
    assert not list(live.parent.glob(".reset_*"))


@pytest.mark.asyncio
async def test_reset_all_removes_what_a_killed_one_left(live: Path) -> None:
    """Its folder holds a whole database, and nothing else ever looked at it."""
    left = live.parent / ".reset_killed" / "databases"
    left.mkdir(parents=True)
    (left / "app.db").write_bytes(b"half a database")
    await _operations().reset_all()
    assert not list(live.parent.glob(".reset_*"))


@pytest.mark.asyncio
async def test_reset_all_that_cannot_build_the_new_database_changes_nothing(live: Path) -> None:
    with (
        patch(
            "chaoscypher_core.services.reset.database_reset.init_database",
            side_effect=RuntimeError("disk full"),
        ),
        pytest.raises(RuntimeError, match="disk full"),
    ):
        await _operations().reset_all()
    with sqlite3.connect(str(live)) as conn:
        assert _count(conn, "graph_nodes") == 1


@pytest.mark.asyncio
async def test_reset_all_leaves_a_working_database_when_a_folder_stays(live: Path) -> None:
    """A folder that cannot be deleted is reported; the database is whole and new."""
    (live.parent / "imports").mkdir()
    with (
        patch(
            "chaoscypher_core.services.reset.database_reset.shutil.rmtree",
            side_effect=OSError("read-only mount"),
        ),
        pytest.raises(OSError, match="read-only mount"),
    ):
        await _operations().reset_all()
    with sqlite3.connect(str(live)) as conn:
        assert _count(conn, "graph_nodes") == 0
        assert _count(conn, "graph_templates") > 0


@pytest.mark.asyncio
async def test_knowledge_reset_empties_graph_and_index_and_keeps_the_templates(live: Path) -> None:
    result = await _operations().reset_knowledge_base()

    assert result["nodes_deleted"] == 1
    assert result["search_indices_cleared"] is True
    with sqlite3.connect(str(live)) as conn:
        assert _count(conn, "graph_nodes") == 0
        assert _count(conn, "fulltext_content") == 0
        assert _count(conn, "graph_templates") > 0


@pytest.mark.parametrize(
    "broken",
    [
        "chaoscypher_core.adapters.sqlite.repos.search.SearchRepository.clear_all_indices",
        "chaoscypher_core.adapters.sqlite.repos.graph.sqlite_repository."
        "GraphRepository.ensure_default_templates_exist",
    ],
    ids=["index", "templates"],
)
@pytest.mark.asyncio
async def test_knowledge_reset_that_fails_partway_changes_nothing(live: Path, broken: str) -> None:
    """It left the graph gone with the index full, or a database with no templates."""
    with sqlite3.connect(str(live)) as conn:
        templates = _count(conn, "graph_templates")
    with patch(broken, side_effect=RuntimeError("boom")), pytest.raises(RuntimeError, match="boom"):
        await _operations().reset_knowledge_base()
    with sqlite3.connect(str(live)) as conn:
        assert _count(conn, "graph_nodes") == 1
        assert _count(conn, "fulltext_content") == 1
        assert _count(conn, "graph_templates") == templates
