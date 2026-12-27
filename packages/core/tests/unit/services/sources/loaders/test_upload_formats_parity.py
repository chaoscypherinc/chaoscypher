# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Every upload gate offers only what a loader reads.

The default allowlist took Word 97 and XML files and the web picker listed
six formats no loader reads, so the upload went through and the source failed
at indexing with "No loader available".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from chaoscypher_core.media_types import (
    EXTENSION_MEDIA_TYPES,
    extension_for_media_type,
    uploadable_extensions,
)
from chaoscypher_core.operations.sources.url_fetch_handler import _content_type_to_extension
from chaoscypher_core.services.sources.loaders.registry import LoaderRegistry
from chaoscypher_core.settings import BatchingSettings, EngineSettings, PathSettings


@pytest.fixture
def readable(tmp_path: Path) -> set[str]:
    """The extensions the built-in loaders read (no user plugins)."""
    settings = EngineSettings(
        paths=PathSettings(
            data_dir=str(tmp_path),
            config_dir=str(tmp_path / "cfg"),
            cache_dir=str(tmp_path / "cache"),
        )
    )
    registry = LoaderRegistry(settings=settings)
    return {extension.lower() for extension in registry.list_supported_extensions()}


def test_the_table_lists_exactly_what_the_built_in_loaders_read(readable: set[str]) -> None:
    assert set(EXTENSION_MEDIA_TYPES) == readable


def test_every_default_upload_type_is_one_of_a_readable_extension(readable: set[str]) -> None:
    read_types = {t for extension in readable for t in EXTENSION_MEDIA_TYPES[extension]}
    assert set(BatchingSettings().upload_content_type_allowlist) <= read_types


def test_the_default_gate_stays_closed_to_media_and_unknown_binaries() -> None:
    """Widening the network gate is the operator's call, never a side effect of the table."""
    allowlist = BatchingSettings().upload_content_type_allowlist
    assert not [t for t in allowlist if t.startswith(("audio/", "video/"))]
    assert not {"application/octet-stream", "image/tiff", "image/bmp"} & set(allowlist)


def test_a_fetched_type_is_stored_under_an_extension_a_loader_reads(readable: set[str]) -> None:
    for media_type in set(BatchingSettings().upload_content_type_allowlist) - {"application/x-tar"}:
        assert _content_type_to_extension(media_type) in readable, media_type
    assert _content_type_to_extension("image/jpeg") == ".jpg"
    assert _content_type_to_extension("application/msword") == ".bin"


def test_a_fetched_plain_tar_is_unsupported_and_an_uploaded_tar_gz_labelled_so_gets_in() -> None:
    """Python's ``mimetypes`` calls a ``.tar.gz`` ``application/x-tar``; a server's plain tar is one."""
    assert extension_for_media_type("application/x-tar") is None
    assert _content_type_to_extension("application/x-tar") == ".bin"
    assert _content_type_to_extension("application/gzip") == ".tar.gz"
    assert "application/x-tar" in BatchingSettings().upload_content_type_allowlist
    assert uploadable_extensions([".tar.gz"], ["application/x-tar"]) == [".tar.gz"]


def test_uploadable_is_what_a_loader_reads_and_the_allowlist_lets_in(readable: set[str]) -> None:
    offered = uploadable_extensions(readable, BatchingSettings().upload_content_type_allowlist)
    assert {".pdf", ".docx", ".xlsx", ".pptx", ".tar.gz"} <= set(offered)
    assert not {".mp3", ".mp4", ".rst", ".doc", ".ttl"} & set(offered)
    # The operator widens the allowlist: the format is offered, nothing else to edit.
    assert ".mp3" in uploadable_extensions(readable, ["audio/mpeg"])
    assert uploadable_extensions([".PDF", ".pdf"], ["*"]) == [".pdf"]


def test_a_plugin_format_is_offered_only_when_unknown_types_get_in() -> None:
    assert uploadable_extensions([".myfmt"], ["application/pdf"]) == []
    assert uploadable_extensions([".myfmt"], ["application/octet-stream"]) == [".myfmt"]
