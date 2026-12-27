# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A failed semantic pass is counted in the caller's ``quality_counts``.

When the embedding step raises inside ``deduplicate_entities_semantic``, the
method falls back silently to exact-string dedup. Every such swallow adds one
``QualityCounter.SEMANTIC_DEDUP_FALLBACKS`` to the counts the caller hands in,
and writes nothing itself: the finalize around it may fail and run again whole,
so its caller records the counts once the result is stored.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from chaoscypher_core.services.quality.counters import QualityCounter
from chaoscypher_core.services.sources.engine.deduplication import service as dedup_service_mod
from chaoscypher_core.services.sources.engine.deduplication.service import EntityProcessor


def _make_entities(n: int = 3) -> list[dict]:
    return [{"name": f"Entity{i}", "type": "Person", "description": f"desc {i}"} for i in range(n)]


@pytest.fixture
def failing_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The embedding step raises."""

    async def _fail(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("embedding service unavailable")

    monkeypatch.setattr(dedup_service_mod, "generate_entity_embeddings", _fail)


@pytest.mark.asyncio
@pytest.mark.usefixtures("failing_embeddings")
async def test_a_failed_pass_adds_one() -> None:
    """To what is already counted; all distinct names survive, without embeddings."""
    counts = {
        QualityCounter.SEMANTIC_DEDUP_FALLBACKS: 1,
        QualityCounter.AGGREGATOR_RELATIONSHIPS_DROPPED: 4,
    }
    unique, _mapping, embeddings = await EntityProcessor().deduplicate_entities_semantic(
        _make_entities(3), embedding_service=MagicMock(), quality_counts=counts
    )
    assert counts == {
        QualityCounter.SEMANTIC_DEDUP_FALLBACKS: 2,
        QualityCounter.AGGREGATOR_RELATIONSHIPS_DROPPED: 4,
    }
    assert len(unique) == 3
    assert embeddings == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("failing_embeddings")
async def test_exact_dedup_runs_after_a_failure_without_counts() -> None:
    """A caller that counts nothing still gets the exact pass's merges."""
    entities = [
        {"name": "Alice", "type": "Person", "description": "protagonist"},
        {"name": "Alice", "type": "Person", "description": "main character"},
        {"name": "Bob", "type": "Person", "description": "antagonist"},
    ]
    unique, _mapping, embeddings = await EntityProcessor().deduplicate_entities_semantic(
        entities, embedding_service=MagicMock()
    )
    assert len(unique) == 2
    assert embeddings == []


@pytest.mark.asyncio
async def test_a_pass_that_works_counts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero vectors: the similarity matrix merges nothing."""

    async def _ok(texts: list[str], *_a: Any, **_kw: Any) -> tuple[list[list[float]], Any]:
        return [[0.0] * 4 for _ in texts], np.zeros((len(texts), 4))

    monkeypatch.setattr(dedup_service_mod, "generate_entity_embeddings", _ok)
    counts: dict[QualityCounter, int] = {}
    await EntityProcessor().deduplicate_entities_semantic(
        _make_entities(2), embedding_service=MagicMock(), quality_counts=counts
    )
    assert counts == {}
