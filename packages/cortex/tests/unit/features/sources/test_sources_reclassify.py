# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Reclassify action: change a source's domain after upload."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from chaoscypher_core.models import ReleasedRows
from chaoscypher_cortex.features.sources.extraction_api import (
    ReclassifyRequest,
    reclassify_source,
)
from chaoscypher_cortex.features.sources.service import SourceService


def test_reclassify_request_model() -> None:
    """ReclassifyRequest is a Pydantic model with a domain field."""
    req = ReclassifyRequest(domain="research")
    assert req.domain == "research"


def test_reclassify_request_rejects_missing_domain() -> None:
    """ReclassifyRequest requires domain."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ReclassifyRequest()  # type: ignore[call-arg]


@pytest.mark.parametrize(
    ("body", "forced_packs", "forced_domain"),
    [
        ({"domain": "medical"}, ["medical"], "medical"),
        ({"packs": ["historical", "literary"]}, ["historical", "literary"], "historical"),
        ({"packs": []}, [], "generic"),  # the floor alone
        ({"domain": "__auto__"}, None, None),  # detection decides
    ],
)
@pytest.mark.asyncio
async def test_reclassify_indexed_source_queues_extraction(
    monkeypatch: pytest.MonkeyPatch,
    body: dict[str, Any],
    forced_packs: list[str] | None,
    forced_domain: str | None,
) -> None:
    """The route on an indexed source queues extraction with the packs of the request."""
    enqueued: list[dict[str, Any]] = []

    async def fake_queue_import_analysis(**kwargs: Any) -> str:
        enqueued.append(kwargs)
        return "tsk_reclassify"

    monkeypatch.setattr(
        "chaoscypher_cortex.features.sources.service.queue_utils.queue_import_analysis",
        fake_queue_import_analysis,
    )

    monkeypatch.setattr(
        "chaoscypher_core.llm_queue.get_provider_factory",
        lambda: MagicMock(get_chat_provider=MagicMock()),
    )

    settings = MagicMock()
    settings.priorities.background = 50

    storage_adapter = MagicMock()
    graph_repository = MagicMock()
    engine_service = MagicMock()
    engine_service.get_source.return_value = {
        "id": "src_rc",
        "status": "indexed",
        "filepath": "/tmp/doc.pdf",
        "file_type": "pdf",
        "filename": "doc.pdf",
    }

    service = SourceService.__new__(SourceService)
    service.engine_service = engine_service
    service.database_name = "default"
    service.settings = settings
    service.storage_adapter = storage_adapter
    service.graph_repository = graph_repository
    service.search_repository = None

    result = await reclassify_source("user", "src_rc", ReclassifyRequest(**body), service)

    assert len(enqueued) == 1
    assert result["source_id"] == "src_rc"
    queued_file_info = enqueued[0]["file_info"]
    assert queued_file_info["forced_packs"] == forced_packs
    assert queued_file_info["forced_domain"] == forced_domain


@pytest.mark.asyncio
async def test_reclassify_committed_source_resets_and_queues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reclassify on a committed source resets graph artifacts and re-queues."""
    enqueued: list[dict[str, Any]] = []

    async def fake_queue_import_analysis(**kwargs: Any) -> str:
        enqueued.append(kwargs)
        return "tsk_reclassify_committed"

    monkeypatch.setattr(
        "chaoscypher_cortex.features.sources.service.queue_utils.queue_import_analysis",
        fake_queue_import_analysis,
    )

    monkeypatch.setattr(
        "chaoscypher_core.llm_queue.get_provider_factory",
        lambda: MagicMock(get_chat_provider=MagicMock()),
    )

    settings = MagicMock()
    settings.priorities.background = 50

    storage_adapter = MagicMock()
    graph_repository = MagicMock()
    graph = MagicMock()
    graph.release_source.return_value = ReleasedRows(deleted_node_ids=frozenset({"n1"}))
    monkeypatch.setattr(
        "chaoscypher_core.services.sources.management.re_extraction."
        "get_transaction_graph_repository",
        lambda adapter, _database_name: graph,
    )
    engine_service = MagicMock()
    engine_service.get_source.return_value = {
        "id": "src_rc2",
        "status": "committed",
        "filepath": "/tmp/doc.pdf",
        "file_type": "pdf",
        "filename": "doc.pdf",
    }

    service = SourceService.__new__(SourceService)
    service.engine_service = engine_service
    service.database_name = "default"
    service.settings = settings
    service.storage_adapter = storage_adapter
    service.graph_repository = graph_repository
    service.search_repository = None

    result = await service.reclassify_source(
        source_id="src_rc2",
        domain="legal",
    )

    # The source must be released from the graph before re-queuing
    graph.release_source.assert_called_once_with("src_rc2")
    storage_adapter.reset_for_re_extraction.assert_called_once_with(
        source_id="src_rc2",
        database_name="default",
    )
    assert len(enqueued) == 1
    assert result["source_id"] == "src_rc2"
    queued_file_info = enqueued[0]["file_info"]
    assert queued_file_info["forced_domain"] == "legal"


@pytest.mark.asyncio
async def test_reclassify_not_found_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reclassify on a non-existent source raises NotFoundError."""
    from chaoscypher_core.exceptions import NotFoundError

    monkeypatch.setattr(
        "chaoscypher_core.llm_queue.get_provider_factory",
        lambda: MagicMock(get_chat_provider=MagicMock()),
    )

    engine_service = MagicMock()
    engine_service.get_source.return_value = None

    service = SourceService.__new__(SourceService)
    service.engine_service = engine_service
    service.database_name = "default"
    service.settings = MagicMock()
    service.storage_adapter = MagicMock()
    service.graph_repository = MagicMock()
    service.search_repository = None

    with pytest.raises(NotFoundError):
        await service.reclassify_source(source_id="no_such", domain="generic")
