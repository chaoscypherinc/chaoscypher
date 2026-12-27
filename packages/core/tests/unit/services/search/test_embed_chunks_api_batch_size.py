# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""An import's embedding calls carry ``batching.embedding_api_batch_size`` texts each."""

from __future__ import annotations

from unittest.mock import MagicMock

from chaoscypher_core.models import BatchEmbedResult
from chaoscypher_core.services.search.engine.index import IndexingService
from chaoscypher_core.settings import EngineSettings


async def test_an_import_uses_the_api_batch_size() -> None:
    """The whole dispatch batch (512) went out in one call, whatever the setting said."""
    settings = EngineSettings()
    settings.batching.embedding_batch_size = 16
    settings.batching.embedding_api_batch_size = 3
    asked: list[tuple[int, int]] = []

    class Provider:
        """Records how each batch is to be split."""

        async def batch_embed(self, texts: list[str], batch_size: int = 64) -> BatchEmbedResult:
            """One vector per text."""
            asked.append((len(texts), batch_size))
            return BatchEmbedResult(
                embeddings=[[1.0]] * len(texts), total=len(texts), provider="local"
            )

    service = IndexingService(
        repository=MagicMock(),
        settings=settings,
        embedding_service=Provider(),  # type: ignore[arg-type]
    )
    vectors = await service._generate_chunk_embeddings(["t"] * 20, batch_size=16)

    assert len(vectors) == 20
    assert asked == [(16, 3), (4, 3)]
