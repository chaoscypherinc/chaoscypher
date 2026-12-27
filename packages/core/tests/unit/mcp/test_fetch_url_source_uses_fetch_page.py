# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The MCP server's URL import fetches through the shared ``fetch_page``.

Site import design, decision 1: one page fetch for every URL import.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from chaoscypher_core.services.sources.web import FetchedPage


_BODY = "# Guide\n\nA body long enough to clear the minimum content length."


@pytest.mark.asyncio
async def test_fetch_url_source_fetches_through_fetch_page() -> None:
    from chaoscypher_core.mcp.server import _fetch_url_source

    engine = MagicMock()
    engine.settings.paths.max_filename_length = 255
    engine.settings.batching.max_upload_bytes = 1000
    page = FetchedPage(
        url="https://example.com/guide",
        final_url="https://example.com/guide",
        content_type="text/html",
        is_binary=False,
        content=_BODY,
        data=None,
        title="Guide",
    )
    fetch = AsyncMock(return_value=page)

    with patch("chaoscypher_core.mcp.server.fetch_page", fetch):
        result = await _fetch_url_source(engine, "https://example.com/guide")

    fetch.assert_awaited_once_with("https://example.com/guide", engine.settings)
    assert result["text"] == _BODY
    assert result["title"] == "Guide"
    assert result["file_size"] == len(page.payload)


def _page(**changes: Any) -> FetchedPage:
    fields: dict[str, Any] = {
        "url": "https://example.com/guide",
        "final_url": "https://example.com/guide",
        "content_type": "text/html",
        "is_binary": False,
        "content": "Enough words to be a page. " * 20,
        "data": None,
        "title": "Guide",
    }
    return FetchedPage(**{**fields, **changes})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (_page(content="", error="HTTP 404"), "Failed to fetch URL: HTTP 404"),
        (
            _page(content=""),
            "The page has no text. It may need JavaScript to show any.",
        ),
        (_page(content="x" * 2000), "Encoded content exceeds max_upload_bytes=1000"),
    ],
    ids=["failed", "empty", "over the cap"],
)
async def test_a_page_that_did_not_load_is_a_failure(page: FetchedPage, reason: str) -> None:
    """A failed load is the import's error, never a source with empty text."""
    from chaoscypher_core.mcp.server import _fetch_url_source

    engine = MagicMock()
    engine.settings.paths.max_filename_length = 255
    engine.settings.batching.max_upload_bytes = 1000

    with patch("chaoscypher_core.mcp.server.fetch_page", AsyncMock(return_value=page)):
        assert await _fetch_url_source(engine, page.url) == {"error": reason}
