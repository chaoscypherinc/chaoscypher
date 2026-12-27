# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Deleting one source takes all its files, the text copy of an older version included."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from chaoscypher_core.mcp.memory import memory_handle
from chaoscypher_core.services.graph.management.source import SourceService
from chaoscypher_core.services.sources.orphan_files import cleanup_orphan_source_files
from tests.unit.mcp.memory_world import build_world, call, memory_sources


if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import SimpleNamespace

DB = "test"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """An engine on ``tmp_path/databases/test``."""
    w = build_world(tmp_path, monkeypatch)
    assert Path(w.engine.settings.paths.data_dir) == tmp_path
    yield w
    w.engine.close()


def _write_files(data_dir: Path, source_id: str) -> list[Path]:
    """The folders of a source: the upload, its page images, the text an older version kept."""
    files = [
        data_dir / "databases" / DB / "sources" / source_id / "report.pdf",
        data_dir / "databases" / DB / "images" / source_id / "page_1.png",
        data_dir / "sources" / source_id / "original.txt",
    ]
    for file in files:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("private")
    return [file.parent for file in files]


def _upload(world: SimpleNamespace, data_dir: Path, source_id: str) -> list[Path]:
    world.storage.upload_source(
        source_id=source_id,
        database_name=DB,
        filename="report.pdf",
        file_content=b"private",
        staging_dir=str(data_dir / "databases" / DB / "sources"),
    )
    return _write_files(data_dir, source_id)


def _service(world: SimpleNamespace) -> SourceService:
    return SourceService(repository=world.storage, database_name=DB, settings=world.engine.settings)


def _sweep(world: SimpleNamespace, data_dir: Path, retention_seconds: int = 0) -> int:
    return cleanup_orphan_source_files(
        staging_dir=data_dir / "databases" / DB / "sources",
        data_dir=data_dir,
        adapter=world.storage,
        database_name=DB,
        retention_seconds=retention_seconds,
    )


def _left(folders: list[Path]) -> list[Path]:
    return [folder for folder in folders if folder.exists()]


def _named(root: Path, name: str) -> list[Path]:
    return [path for path in root.rglob("*") if path.name == name]


def test_a_deleted_source_leaves_no_file(world: SimpleNamespace, tmp_path: Path) -> None:
    """The text copy stayed in the data folder for good."""
    folders = _upload(world, tmp_path, "s1")
    kept = _upload(world, tmp_path, "s2")

    assert _service(world).delete_source("s1").deleted

    assert _left(folders) == []
    assert _left(kept) == kept


async def test_forget_leaves_no_file(world: SimpleNamespace, tmp_path: Path) -> None:
    await call(world.server, "remember", {"text": "The weather was grey.", "by": "alice"})
    memory_id = memory_sources(world.storage)[0]["id"]
    # Remembering writes none: its words are in the database only.
    assert _named(tmp_path, memory_id) == []
    folders = _write_files(tmp_path, memory_id)

    handle = memory_handle(memory_id, [memory_id])
    await call(world.server, "forget", {"handle": handle, "confirm": True})

    assert memory_sources(world.storage) == []
    assert _left(folders) == []


async def test_remove_document_leaves_no_file(world: SimpleNamespace, tmp_path: Path) -> None:
    folders = _upload(world, tmp_path, "s1")
    await call(world.server, "remove_document", {"source_id": "s1"})
    assert world.storage.get_source("s1", DB) is None
    assert _left(folders) == []


def test_a_delete_that_fails_keeps_the_files(world: SimpleNamespace, tmp_path: Path) -> None:
    folders = _upload(world, tmp_path, "s1")

    def refuse(_graph: Any) -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _service(world).delete_source("s1", commit_with=refuse)

    assert world.storage.get_source("s1", DB) is not None
    assert _left(folders) == folders


@pytest.mark.parametrize("by", ["delete", "sweep"])
def test_the_text_stays_while_a_copied_database_has_the_source(
    world: SimpleNamespace, tmp_path: Path, by: str
) -> None:
    """The text's folder is shared: a database folder copied by hand has the same ids."""

    def remove() -> None:
        if by == "delete":
            assert _service(world).delete_source("s1").deleted
        else:
            assert _sweep(world, tmp_path) == 1

    def files() -> list[Path]:
        return _upload(world, tmp_path, "s1") if by == "delete" else _write_files(tmp_path, "s1")

    upload, images, text = files()
    copy = tmp_path / "databases" / "copy" / "sources" / "s1"
    shutil.copytree(upload, copy)

    remove()
    assert _left([upload, images, text, copy]) == [text, copy]

    # The copy is gone too: nothing else has the source, so its text goes with it.
    shutil.rmtree(copy)
    files()
    remove()
    assert not text.exists()


def test_nothing_else_in_the_shared_folder_is_touched(
    world: SimpleNamespace, tmp_path: Path
) -> None:
    text = _upload(world, tmp_path, "s1")[2]
    (text / "mine.txt").write_text("keep")
    (text.parent / "loose.txt").write_text("keep")

    assert _service(world).delete_source("s1").deleted

    assert sorted(path.name for path in text.parent.rglob("*")) == ["loose.txt", "mine.txt", "s1"]


def test_a_file_read_in_place_stays(world: SimpleNamespace, tmp_path: Path) -> None:
    mine = tmp_path / "mine" / "notes.md"
    mine.parent.mkdir()
    mine.write_text("keep")
    folders = _upload(world, tmp_path, "s1")
    world.storage.update_source("s1", {"filepath": str(mine)})

    assert _service(world).delete_source("s1").deleted

    assert mine.read_text() == "keep"
    assert _left(folders) == []


def test_files_that_could_not_be_deleted_are_swept_later(
    world: SimpleNamespace, tmp_path: Path
) -> None:
    folders = _upload(world, tmp_path, "s1")

    with patch("shutil.rmtree", side_effect=OSError("busy")):
        assert _service(world).delete_source("s1").deleted
    assert _left(folders) == folders

    assert _sweep(world, tmp_path) == 1
    assert _left(folders) == []


def test_the_sweep_finds_page_images_whose_source_is_gone(
    world: SimpleNamespace, tmp_path: Path
) -> None:
    """A page rendered during a reset came back with no upload folder to find it by."""
    kept = _upload(world, tmp_path, "s1")
    images = [tmp_path / "databases" / DB / "images" / name for name in ("old", "fresh")]
    for folder in images:
        folder.mkdir()
        (folder / "page_1.png").write_bytes(b"private")
    two_days_ago = time.time() - 2 * 86400
    for folder in (images[0], *kept):
        os.utime(folder, (two_days_ago, two_days_ago))

    assert _sweep(world, tmp_path, retention_seconds=86400) == 1

    assert _left(images) == [images[1]]
    assert _left(kept) == kept
