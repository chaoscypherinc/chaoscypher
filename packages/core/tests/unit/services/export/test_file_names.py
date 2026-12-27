# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The file names a package from 0.8 or earlier carries, found and left out.

Such a package marks no title. An upload's title was its file name, and its
``sourceType`` that file's extension; only a document with entities in the package has
its name on them too.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import ccx
import pytest

from chaoscypher_core.services.export.ccx_mapping import (
    PREVIEW_ASSET_PATH,
    TITLE_IS_FILE_NAME_KEY,
    reads_as_file_name,
    source_records,
)
from chaoscypher_core.services.export.file_names import (
    file_named_documents,
    names_on_entities,
    without_file_names,
)
from chaoscypher_core.services.sources.loaders.registry import LoaderRegistry
from chaoscypher_core.settings import EngineSettings, PathSettings


def _older_package(
    *documents: dict[str, Any],
    entity_of: str | None = None,
    title: str | None = None,
    preview: bool = False,
) -> ccx.CCXPackage:
    """A package as 0.8 wrote it, with one entity of the document ``entity_of`` names."""
    builder = ccx.PackageBuilder(name="pkg", package_version="1.0.0", license="MIT", title=title)
    entities = [{"@id": "urn:x:node/1", "name": "Moscow", "source_document_name": entity_of}]
    graph = {"@graph": entities if entity_of else []}
    builder.add_graph("ccx", "knowledge", graph, role="default")
    for n, document in enumerate(documents):
        record = {"@id": f"urn:x:source/{n}", "@type": "ccx:Source", **document}
        builder.add_source(record, text=f"Text {n}.".encode() if "text" not in document else None)
    if preview:
        builder.add_asset(b"a picture", "image/png", path=PREVIEW_ASSET_PATH)
    return ccx.open_package(builder.build())


def _holds(package: ccx.CCXPackage, name: str) -> bool:
    return any(name.encode() in package.container.read(n) for n in package.container.names())


@pytest.mark.parametrize(
    "document",
    [
        {"title": "layoffs.pdf", "sourceType": "pdf"},
        {"title": "Layoffs.PDF", "sourceType": "pdf"},
        {"title": "layoffs.xyz", "sourceType": "xyz"},  # a loader plugin's
        {"title": "layoffs.pdf", "sourceType": "imported"},
        {"title": "layoffs.pdf"},  # before 0.6 no type was written
        {"title": "layoffs", "sourceType": "file", "text": None},  # never read
    ],
    ids=["upload", "upper case", "plugin", "imported", "no type", "no extension"],
)
def test_a_file_name_no_entity_carries_is_found_and_left_out(document: dict[str, Any]) -> None:
    package = _older_package(document, {"title": "other.txt", "sourceType": "txt"})
    assert names_on_entities(package) == []
    assert file_named_documents(package) == [document["title"], "other.txt"]

    clean = ccx.open_package(without_file_names(package))
    assert clean.validate().ok
    assert len(clean.sources()) == 2
    assert not _holds(clean, document["title"])
    assert not _holds(clean, "other.txt")


@pytest.mark.parametrize(
    "document",
    [
        {"title": "Annual plan", "sourceType": "pdf"},
        {"title": "Annual plan", "sourceType": "imported"},
        {"title": "Annual plan", "sourceType": "file"},
        {"title": "llms.txt", "sourceType": "webpage"},
        {"title": "Annual plan"},
    ],
    ids=["upload", "imported", "file", "web page", "no type"],
)
def test_a_title_of_its_own_stays(document: dict[str, Any]) -> None:
    package = _older_package(document, entity_of="layoffs.pdf", preview=True)
    assert file_named_documents(package) == []

    clean = ccx.open_package(without_file_names(package))
    assert [record["title"] for record in clean.sources()] == [document["title"]]
    assert not _holds(clean, "layoffs.pdf")
    assert clean.asset_bytes(PREVIEW_ASSET_PATH) == b"a picture"


def test_a_name_kept_as_a_title_is_marked() -> None:
    package = _older_package(
        {"title": "layoffs.pdf", "sourceType": "pdf"}, entity_of="other.txt", preview=True
    )
    kept = ccx.open_package(without_file_names(package, keep_titles=True))
    (record,) = kept.sources()
    assert (record["title"], record[TITLE_IS_FILE_NAME_KEY]) == ("layoffs.pdf", True)
    assert kept.asset_bytes(PREVIEW_ASSET_PATH) == b"a picture"


@pytest.mark.parametrize(
    ("documents", "title", "stays"),
    [
        ([{"title": "a.pdf", "sourceType": "pdf"}], None, False),
        ([{"sourceType": "file"}], None, False),  # untitled: drawn under its file name
        ([], None, False),  # a package without its sources does not say
        ([{"title": "a.pdf", "sourceType": "pdf"}], "My research", True),
        ([{"title": f"{n}.pdf", "sourceType": "pdf"} for n in "ab"], None, True),
    ],
    ids=["one", "one untitled", "none", "titled package", "two"],
)
def test_a_preview_with_a_file_name_drawn_on_it_goes(
    documents: list[dict[str, Any]], title: str | None, stays: bool
) -> None:
    """Its heading is the package's title, or the one document's name, or the database's."""
    package = _older_package(*documents, entity_of="a.pdf", title=title, preview=True)
    clean = ccx.open_package(without_file_names(package))
    assert clean.validate().ok
    assert clean.container.has(PREVIEW_ASSET_PATH) is stays


@pytest.mark.parametrize("file_names", [True, False])
def test_an_imported_documents_title_stays(file_names: bool) -> None:
    """The importer writes a package's title as the document's file name too."""
    row = {"id": "s1", "title": "The Book", "filename": "The Book", "source_type": "imported"}
    record = source_records(row, [], None, file_names=file_names)[0]
    assert record["title"] == "The Book"
    assert TITLE_IS_FILE_NAME_KEY not in record


@pytest.mark.parametrize("title", ["scan.pdf", None])
def test_an_imported_documents_file_name_is_still_one(title: str | None) -> None:
    """A package without marks brings the name as a title, a marked one as no title."""
    row = {"id": "s1", "title": title, "filename": "scan.pdf", "source_type": "imported"}
    record = source_records(row, [], None)[0]
    assert (record["title"], record[TITLE_IS_FILE_NAME_KEY]) == ("scan.pdf", True)
    assert "title" not in source_records(row, [], None, file_names=False)[0]


def test_an_uploads_file_name_is_one_whatever_it_reads_like() -> None:
    row = {"id": "s1", "title": "LICENSE", "filename": "LICENSE", "source_type": "file"}
    assert "title" not in source_records(row, [], None, file_names=False)[0]


def test_every_file_a_loader_reads_is_known_by_its_ending(tmp_path: Path) -> None:
    paths = PathSettings(
        data_dir=str(tmp_path), config_dir=str(tmp_path / "cfg"), cache_dir=str(tmp_path / "cache")
    )
    registry = LoaderRegistry(settings=EngineSettings(paths=paths))
    extensions = registry.list_supported_extensions()
    assert ".pdf" in extensions
    assert [e for e in extensions if not reads_as_file_name(f"name{e}")] == []
