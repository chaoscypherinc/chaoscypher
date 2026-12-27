# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""One text longer than the model reads costs its own vector, never its neighbours'."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from structlog.testing import capture_logs

from chaoscypher_core.cache.embedding import CachedEmbeddingProvider
from chaoscypher_core.cache.sqlite_store import SqliteCacheStore
from chaoscypher_core.exceptions import EmbeddingTextTooLongError
from chaoscypher_core.services.embedding_skips import (
    SkippedText,
    embed_readable,
    skipped_lines,
    skipped_note,
    tell_skipped,
)
from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
    generate_entity_embeddings,
)
from chaoscypher_core.testing.embedding import FakeEmbeddingProvider


LONG = "long " * 1000


async def test_only_the_long_texts_have_no_vector() -> None:
    provider = FakeEmbeddingProvider(dimensions=4, max_chars=2048)
    texts = [f"text {i}" for i in range(150)]
    texts[70] = texts[149] = LONG
    vectors, refused = await embed_readable(provider, texts)
    assert sorted(refused) == [70, 149]
    assert "2,048 tokens" in refused[70]
    assert [i for i, v in enumerate(vectors) if not v] == [70, 149]
    plain = await FakeEmbeddingProvider(dimensions=4).batch_embed(texts)
    assert vectors[71] == plain.embeddings[71]


async def test_all_that_fit_are_one_call_and_another_error_is_raised() -> None:
    provider = FakeEmbeddingProvider(dimensions=4, max_chars=2048)
    assert (await embed_readable(provider, ["a", "b"]))[1] == {}
    assert provider.call_count == 1
    with (
        patch.object(provider, "batch_embed", side_effect=RuntimeError("down")),
        pytest.raises(RuntimeError),
    ):
        await embed_readable(provider, ["a"])


async def test_through_the_cache_the_callers_own_positions_are_named(tmp_path: Path) -> None:
    inner = FakeEmbeddingProvider(dimensions=4, max_chars=2048)
    cached = CachedEmbeddingProvider(
        inner, SqliteCacheStore(tmp_path / "c.db", max_bytes=1 << 24), model_build="b"
    )
    await cached.batch_embed(["known"])
    with pytest.raises(EmbeddingTextTooLongError) as caught:
        await cached.batch_embed(["known", LONG, "new", LONG])
    assert sorted(caught.value.refused) == [1, 3]
    vectors, refused = await embed_readable(cached, ["known", LONG, "new", LONG])
    assert sorted(refused) == [1, 3]
    assert vectors[0] and vectors[2] and not vectors[1]


async def test_an_entity_without_a_vector_is_like_no_other() -> None:
    provider = FakeEmbeddingProvider(dimensions=4, max_chars=2048)
    raw, normalized = await generate_entity_embeddings(["a", LONG, "a"], provider)
    assert raw[1] == [] and normalized.shape == (3, 4)
    assert normalized[0] @ normalized[2] == pytest.approx(1.0, abs=1e-6)
    assert normalized[0] @ normalized[1] == 0


def test_the_person_is_told_how_many_and_why_and_no_log_names_a_row() -> None:
    rows = [
        SkippedText.of("node", f"n{i}", "Aunt Lise\n" * 50, LONG, "too long") for i in range(25)
    ]
    with (
        capture_logs() as logs,
        patch("chaoscypher_core.services.embedding_skips.event_bus") as bus,
    ):
        tell_skipped(rows)
        tell_skipped([])
    bus.emit.assert_called_once()
    assert "25 texts were skipped (25 nodes): too long" in bus.emit.call_args.kwargs["action"]
    assert "Lise" not in f"{logs}{bus.emit.call_args}"
    assert skipped_note([]) == ""
    lines = skipped_lines(rows)
    assert lines[-1] == "and 5 more" and "\n" not in lines[0] and len(lines[0]) < 140
