# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``embed_template`` on an engine, whose graph and storage sessions are two."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from chaoscypher_core.bootstrap import Engine
from chaoscypher_core.services.graph.management.embedding import (
    TemplateEmbeddingService,
    embed_template,
)
from chaoscypher_core.settings import EngineSettings
from chaoscypher_core.testing.embedding import FakeEmbeddingProvider


if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_one_templates_vector_and_search_row_are_both_committed(tmp_path: Path) -> None:
    """``template update`` embeds one and exits: a search row left in an open transaction is lost."""
    settings = EngineSettings()
    settings.search.enable_vector_search = True
    settings.search.vector_dimensions = 8
    provider = FakeEmbeddingProvider(dimensions=8)
    with patch(
        "chaoscypher_core.adapters.embedding.factory.create_embedding_provider",
        return_value=provider,
    ):
        engine = Engine(str(tmp_path / "databases" / "test"), settings=settings)
    try:
        template = engine.graph_repository.list_templates()[0]
        assert await embed_template(
            template,
            TemplateEmbeddingService(provider),
            graph=engine.graph_repository,
            search=engine.search_repository,
        )
        # counted on a connection of its own, as the next process would see it
        assert engine.search_repository.count_vectors("template") == 1
    finally:
        engine.close()
