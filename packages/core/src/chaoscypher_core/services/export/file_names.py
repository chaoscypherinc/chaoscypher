# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The documents' file names a finished package carries, and a copy without them.

An untitled document is exported under its file name, marked
:data:`~chaoscypher_core.services.export.ccx_mapping.TITLE_IS_FILE_NAME_KEY`. Up to
0.8 there was no mark, and every entity carried its document's file name, titled or
not (:data:`~chaoscypher_core.services.export.ccx_mapping.SOURCE_NAME_PROPERTY`). A
document whose entities are not in the package, or that has none, is then known only by
how its title reads. The graph preview of a single document has its name drawn on it.
A package is often built once and shared later, so all of this works on the ``.ccx`` itself.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.models import MEMORY_SOURCE_TYPE
from chaoscypher_core.services.export.ccx_mapping import (
    PREVIEW_ASSET_PATH,
    SOURCE_NAME_PROPERTY,
    TITLE_IS_FILE_NAME_KEY,
    reads_as_file_name,
)


if TYPE_CHECKING:
    from collections.abc import Container

    from ccx import CCXPackage


# The source types whose title was never a file name: a web page's is the page's own.
_NOT_FILES = frozenset({"webpage", MEMORY_SOURCE_TYPE})

# The source type of an upload whose name has no extension, among others.
_BARE_FILE = "file"


def _entities(document: dict[str, Any]) -> list[dict[str, Any]]:
    """The objects of one graph document."""
    return [obj for obj in document.get("@graph") or [] if isinstance(obj, dict)]


def is_signed(package: CCXPackage) -> bool:
    """Whether the package is signed: a changed copy's signature would no longer hold."""
    return bool(package.manifest.raw.get("signatures"))


def names_on_entities(package: CCXPackage) -> list[str]:
    """The file names an older package carries on its entities, each once."""
    names = (
        str(entity[SOURCE_NAME_PROPERTY])
        for graph in package.graph_documents()
        for entity in _entities(graph.doc)
        if entity.get(SOURCE_NAME_PROPERTY)
    )
    return list(dict.fromkeys(names))


def _titled_by_file(record: dict[str, Any], on_entities: Container[str]) -> bool:
    """Whether a source record's title is a file name.

    It is marked as one, or its entities carry it. Else it reads as one, or it names an
    upload without an extension: no loader reads those, so the record has no text.
    """
    title = record.get("title")
    if record.get(TITLE_IS_FILE_NAME_KEY) or title in on_entities:
        return True
    source_type = str(record.get("sourceType") or "")
    if not title or source_type in _NOT_FILES:
        return False
    return reads_as_file_name(str(title), source_type) or (
        source_type == _BARE_FILE and not record.get("text")
    )


def _preview_names_a_file(package: CCXPackage, records: list[dict[str, Any]]) -> bool:
    """Whether the graph preview may show a file name, given the records without them.

    Its heading is the package's title, else the name of the only document there is.
    """
    if package.manifest.title is not None:
        return False
    sources = [record for record in records if record.get("@type") == "ccx:Source"]
    return len(sources) < 2 and not any(record.get("title") for record in sources)


def file_named_documents(package: CCXPackage) -> list[str]:
    """The titles in the package that are the document's file name, each once."""
    on_entities = names_on_entities(package)
    names = (
        str(record.get("title"))
        for record in package.sources()
        if _titled_by_file(record, on_entities)
    )
    return list(dict.fromkeys(names))


def without_file_names(package: CCXPackage, *, keep_titles: bool = False) -> bytes:
    """The package's bytes with the file names left out and nothing else changed.

    With ``keep_titles`` only the entities lose them: a document that has no other title
    still shows its file name, marked as one. Without it, a graph preview that may have a
    file name drawn on it goes too.

    Raises:
        ValidationError: For a signed package, whose signature would no longer hold.
    """
    from ccx import PackageBuilder

    if is_signed(package):
        msg = "The package is signed, so its file names cannot be left out; export it again"
        raise ValidationError(msg, field="file_names")
    on_entities = names_on_entities(package)
    graphs = package.graph_documents()
    for graph in graphs:
        for entity in _entities(graph.doc):
            entity.pop(SOURCE_NAME_PROPERTY, None)
    records: list[dict[str, Any]] = []
    for record in package.sources():
        kept = dict(record)
        if _titled_by_file(record, on_entities):
            if keep_titles:
                kept[TITLE_IS_FILE_NAME_KEY] = True
            else:
                kept.pop(TITLE_IS_FILE_NAME_KEY, None)
                kept.pop("title", None)
        records.append(kept)
    manifest = package.manifest
    if not keep_titles and _preview_names_a_file(package, records):
        assets = tuple(asset for asset in manifest.assets if asset.path != PREVIEW_ASSET_PATH)
        manifest = replace(manifest, assets=assets)
    edited = SimpleNamespace(
        manifest=manifest,
        context=package.context,
        graph_documents=lambda: graphs,
        asset_bytes=package.asset_bytes,
    )
    builder = PackageBuilder.from_package(edited)
    for record in records:  # written in place of the package's own list
        builder.add_source(record)
    data: bytes = builder.build()
    return data


__all__ = ["file_named_documents", "is_signed", "names_on_entities", "without_file_names"]
