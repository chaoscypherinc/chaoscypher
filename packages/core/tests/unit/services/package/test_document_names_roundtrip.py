# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What an untitled document is called after its package is imported.

By its file name when the sharer keeps file names; without them, by a neutral name:
never by the internal id of the database it came from.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from sqlmodel import SQLModel, select

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.adapters.sqlite.models import SourceRow
from chaoscypher_core.app_config import get_settings
from chaoscypher_core.app_config.engine_factory import build_engine_settings
from chaoscypher_core.repo_factories.graph_factory import get_transaction_graph_repository
from chaoscypher_core.services.export import CcxExporter
from chaoscypher_core.services.package.importer import CcxImporter, ImportOptions


def _open(folder: Path) -> SqliteAdapter:
    folder.mkdir()
    SQLModel.metadata.create_all(get_engine(folder / "app.db"), checkfirst=True)
    adapter = SqliteAdapter(str(folder / "app.db"), database_name="default")
    adapter.connect()
    return adapter


@pytest.fixture
def sharer(tmp_path: Path) -> Generator[SqliteAdapter]:
    """Two uploads (their file name is their title) and a document with a title."""
    adapter = _open(tmp_path / "sharer")
    assert adapter.session is not None
    for source_id, title in (("u1", "a.pdf"), ("u2", "b.pdf"), ("t1", "War and Peace")):
        adapter.session.add(
            SourceRow(
                id=source_id,
                database_name="default",
                title=title,
                filename=title if title.endswith(".pdf") else "wp.txt",
                filepath="",
                source_type="upload",
                status="committed",
                full_text="Some text.",
            )
        )
    adapter.session.commit()
    yield adapter
    adapter.disconnect()


@pytest.fixture
def reader(tmp_path: Path) -> Generator[SqliteAdapter]:
    adapter = _open(tmp_path / "reader")
    yield adapter
    adapter.disconnect()


def _package(adapter: SqliteAdapter, *, file_names: bool, sources: list[str]) -> bytes:
    return CcxExporter(
        graph_repository=get_transaction_graph_repository(adapter, "default"),
        sources_repository=adapter,
        settings=build_engine_settings(get_settings()),
    ).export(include_embeddings=False, source_ids=sources, include_file_names=file_names)


async def _load(adapter: SqliteAdapter, package: bytes) -> None:
    stats = await CcxImporter(
        graph_repository=get_transaction_graph_repository(adapter, "default"),
        sources_repository=adapter,
    ).import_from_bytes(package, ImportOptions(database_name="default"))
    assert stats.is_success, stats.errors


def _names(adapter: SqliteAdapter) -> list[tuple[str | None, str]]:
    assert adapter.session is not None
    rows = adapter.session.exec(select(SourceRow).order_by(SourceRow.filename)).all()
    return [(row.title, row.filename) for row in rows]


_ALL = ["u1", "u2", "t1"]


@pytest.mark.asyncio
async def test_a_kept_file_name_names_the_document(
    sharer: SqliteAdapter, reader: SqliteAdapter
) -> None:
    await _load(reader, _package(sharer, file_names=True, sources=_ALL))
    assert _names(reader) == [
        ("War and Peace", "War and Peace"),
        (None, "a.pdf"),
        (None, "b.pdf"),
    ]


@pytest.mark.asyncio
async def test_without_file_names_the_document_has_a_neutral_name(
    sharer: SqliteAdapter, reader: SqliteAdapter
) -> None:
    package = _package(sharer, file_names=False, sources=_ALL)
    await _load(reader, package)
    named = [
        (None, "Untitled document 1"),
        (None, "Untitled document 2"),
        ("War and Peace", "War and Peace"),
    ]
    assert _names(reader) == named
    await _load(reader, package)
    assert _names(reader) == named


@pytest.mark.asyncio
async def test_the_only_untitled_document_needs_no_number(
    sharer: SqliteAdapter, reader: SqliteAdapter
) -> None:
    await _load(reader, _package(sharer, file_names=False, sources=["u1", "t1"]))
    assert (None, "Untitled document") in _names(reader)


@pytest.mark.asyncio
async def test_a_package_without_names_takes_no_name_away(
    sharer: SqliteAdapter, reader: SqliteAdapter
) -> None:
    """A later version of the package, or the reader's own name for the document."""
    await _load(reader, _package(sharer, file_names=True, sources=_ALL))
    before = _names(reader)
    await _load(reader, _package(sharer, file_names=False, sources=_ALL))
    assert _names(reader) == before


@pytest.mark.asyncio
async def test_an_id_an_older_import_left_as_the_name_is_replaced(
    sharer: SqliteAdapter, reader: SqliteAdapter
) -> None:
    package = _package(sharer, file_names=False, sources=["u1"])
    await _load(reader, package)
    assert reader.session is not None
    reader.session.exec(select(SourceRow)).one().filename = "u1"
    reader.session.commit()
    await _load(reader, package)
    assert _names(reader) == [(None, "Untitled document")]


@pytest.mark.asyncio
@pytest.mark.parametrize("file_names", [True, False])
async def test_a_title_given_here_stays(
    sharer: SqliteAdapter, reader: SqliteAdapter, file_names: bool
) -> None:
    """Whatever the document's file name was: an older import's id, or a real one."""
    package = _package(sharer, file_names=file_names, sources=["u1", "u2"])
    await _load(reader, package)
    assert reader.session is not None
    rows = reader.session.exec(select(SourceRow).order_by(SourceRow.filename)).all()
    rows[0].title, rows[1].title = "My notes", "My report"
    rows[0].filename = "u1"
    reader.session.commit()
    await _load(reader, package)
    assert {title for title, _ in _names(reader)} == {"My notes", "My report"}


@pytest.mark.asyncio
async def test_no_two_documents_get_the_same_neutral_name(
    sharer: SqliteAdapter, reader: SqliteAdapter
) -> None:
    """Also across packages, and beside a title that a person typed."""
    await _load(reader, _package(sharer, file_names=False, sources=["u1"]))
    await _load(reader, _package(sharer, file_names=False, sources=["u2"]))
    assert [name for _, name in _names(reader)] == ["Untitled document", "Untitled document 2"]
    assert reader.session is not None
    for row in reader.session.exec(select(SourceRow)).all():
        row.ccx_iri, row.title = None, "Untitled document 3"
    reader.session.commit()
    await _load(reader, _package(sharer, file_names=False, sources=["u1", "u2"]))
    assert [name for _, name in _names(reader)] == [
        "Untitled document",
        "Untitled document 1",
        "Untitled document 2",
        "Untitled document 4",
    ]
