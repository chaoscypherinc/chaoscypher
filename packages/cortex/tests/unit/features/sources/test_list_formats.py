# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""GET /sources/formats lists what an upload gets through with, and nothing else."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from chaoscypher_core.app_config import Settings
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.media_types import EXTENSION_MEDIA_TYPES
from chaoscypher_cortex.features.sources import api as sources_api
from chaoscypher_cortex.features.sources.upload_service import UploadService


def _settings(tmp_path: Path) -> Settings:
    settings = Settings()
    settings.paths.data_dir = str(tmp_path)
    return settings


def _accepted_by_the_upload_route(settings: Settings, extension: str) -> bool:
    service = UploadService(settings=settings, source_processing_service=AsyncMock())
    for media_type in EXTENSION_MEDIA_TYPES[extension]:
        try:
            service.validate_content_type(MagicMock(content_type=media_type))
        except ValidationError:
            continue
        return True
    return False


@pytest.mark.asyncio
async def test_the_list_is_what_the_upload_route_accepts(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    offered = (await sources_api.list_formats(_="user", settings=settings)).extensions

    assert set(offered) == {
        extension
        for extension in EXTENSION_MEDIA_TYPES
        if _accepted_by_the_upload_route(settings, extension)
    }
    assert ".pdf" in offered
    assert not {".doc", ".odt", ".rtf", ".ttl", ".rdf", ".nt", ".mp3"} & set(offered)


@pytest.mark.asyncio
async def test_a_widened_allowlist_widens_the_list(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.batching.upload_content_type_allowlist.append("audio/mpeg")

    offered = (await sources_api.list_formats(_="user", settings=settings)).extensions

    assert ".mp3" in offered
