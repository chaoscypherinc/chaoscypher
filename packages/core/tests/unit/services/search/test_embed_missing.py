# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``embed_missing``: the rows written while vector search was off get their vectors, once.

Two engines share one database: a keyword-only one (vector search off, the default
dimensions) writes two memories and a node, then a vector one (8 dimensions, a fake
embedder) writes one memory and one node with their vectors. The service then runs
with the vector engine's repositories.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import text
from structlog.testing import capture_logs

from chaoscypher_core import Engine
from chaoscypher_core.adapters.sqlite.repos import search as search_module
from chaoscypher_core.services.graph.management import release
from chaoscypher_core.services.graph.management.release import (
    reembed_nodes,
    refresh_node_search,
)
from chaoscypher_core.services.search.engine.embed_missing import (
    EmbedMissingCounts,
    embed_missing,
)
from chaoscypher_core.services.search.engine.index import (
    IndexingService,
    index_source_chunk_vectors,
)
from chaoscypher_core.services.search.engine.search import SearchService
from chaoscypher_core.settings import EngineSettings
from chaoscypher_core.testing.embedding import FakeEmbeddingProvider
from chaoscypher_core.utils.id import generate_hex_id


if TYPE_CHECKING:
    from chaoscypher_core.models import BatchEmbedResult, EmbedResult


DIMS = 8


class _RecordingProvider(FakeEmbeddingProvider):
    """The fake embedder, keeping every text it was asked to embed."""

    def __init__(self, dimensions: int = DIMS) -> None:
        super().__init__(dimensions=dimensions)
        self.texts: list[str] = []

    async def batch_embed(self, texts: list[str], batch_size: int = 64) -> BatchEmbedResult:
        self.texts.extend(texts)
        return await super().batch_embed(texts, batch_size=batch_size)

    async def embed(self, text: str) -> EmbedResult:
        self.texts.append(text)
        return await super().embed(text)


def _engine(path: Path, *, vectors: bool, provider: Any = None) -> Engine:
    settings = EngineSettings()
    settings.search.enable_vector_search = vectors
    if vectors:
        settings.search.vector_dimensions = DIMS
    with patch(
        "chaoscypher_core.adapters.embedding.factory.create_embedding_provider",
        return_value=provider,
    ):
        return Engine(str(path / "databases" / "test"), settings=settings)


async def _remember(engine: Engine, text: str) -> str:
    source_id = generate_hex_id()
    await engine.process_document(
        text,
        source_id=source_id,
        filename="memory.txt",
        auto_confirm=True,
        source_type="memory",
        extract=False,
    )
    return source_id


@pytest.fixture
async def two_engines(tmp_path: Path) -> Generator[SimpleNamespace]:
    # the keyword-only period first (its database opened at the default dimensions) ...
    off = _engine(tmp_path, vectors=False)
    lise = await _remember(off, "Lise sings.")
    anna = await _remember(off, "Anna keeps bees in Lyon.")
    off.add_node("Person", "Lise")
    off.close()  # the templates are the database's own, and as vectorless

    # ... then vector search on, at another dimension, with rows of its own
    provider = _RecordingProvider()
    on = _engine(tmp_path, vectors=True, provider=provider)
    pierre = await _remember(on, "Pierre Bezukhov moved to Lyon.")
    index_source_chunk_vectors(
        on.storage_adapter, on.search_repository, pierre, page_size=100
    )  # as a commit pushes them
    node = on.add_node("Person", "Pierre Bezukhov")
    await reembed_nodes(on.graph_repository, [node.id], provider, search=on.search_repository)

    templates = [
        f"{t.name}. {t.description or ''}"
        for t in on.graph_repository.list_templates(include_disabled_sources=True)
    ]
    provider.texts.clear()
    yield SimpleNamespace(
        engine=on,
        provider=provider,
        pierre=pierre,
        lise=lise,
        anna=anna,
        node=node.id,
        templates=templates,
    )
    on.close()


async def _run(world: SimpleNamespace, provider: Any = None) -> EmbedMissingCounts:
    engine = world.engine
    return await embed_missing(
        storage=engine.storage_adapter,
        graph=engine.graph_repository,
        search=engine.search_repository,
        provider=provider or world.provider,
        settings=engine.settings,
    )


def _chunk(engine: Engine, source_id: str) -> dict[str, Any]:
    engine.storage_adapter.session.expire_all()
    (chunk,), _ = engine.storage_adapter.get_chunks_by_source(source_id, include_embeddings=True)
    return chunk


class _Down(FakeEmbeddingProvider):
    """An embedding model that does not answer."""

    async def batch_embed(self, texts: list[str], batch_size: int = 64) -> BatchEmbedResult:
        raise RuntimeError("the model is not answering")


async def test_a_failed_reembed_takes_the_old_vector_out_of_the_search(
    two_engines: SimpleNamespace,
) -> None:
    """No search answers by the node's earlier text, and ``--embed-missing`` puts it back."""
    engine, node = two_engines.engine, two_engines.node
    search = engine.search_repository
    with capture_logs() as logs, pytest.raises(RuntimeError, match="not answering"):
        await refresh_node_search(
            engine.graph_repository, [node], _Down(dimensions=DIMS), search=search
        )
    assert search.count_vectors("node") == 0
    assert [i for i, _ in search.keyword_search("Bezukhov", item_type="node")] == [node]
    (told,) = [e for e in logs if e["event"] == "changed_nodes_not_embedded"]
    assert told["old_vectors_left"] is False

    await _run(two_engines)
    assert search.count_vectors("node") == 2  # this one, and the one never embedded


async def test_an_old_vector_that_cannot_be_removed_is_told(
    two_engines: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = two_engines.engine
    search = engine.search_repository
    bus = MagicMock()
    monkeypatch.setattr(release, "event_bus", bus)

    def fail(*_args: Any, **_kwargs: Any) -> int:
        raise OSError("disk I/O error")

    monkeypatch.setattr(search_module, "_delete_rows", fail)
    with capture_logs() as logs, pytest.raises(RuntimeError, match="not answering"):
        await refresh_node_search(
            engine.graph_repository, [two_engines.node], _Down(dimensions=DIMS), search=search
        )
    assert search.count_vectors("node") == 1
    (told,) = [e for e in logs if e["event"] == "changed_nodes_not_embedded"]
    assert told["old_vectors_left"] is True
    assert "still finds it by the earlier text" in bus.emit.call_args.kwargs["action"]


async def test_an_index_write_that_fails_is_raised_and_told(
    two_engines: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search repository swallows a failure when it is given no session."""
    engine = two_engines.engine
    search = engine.search_repository

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk I/O error")

    monkeypatch.setattr(search, "_upsert_vectors_bulk", fail)
    with capture_logs() as logs, pytest.raises(OSError, match="disk"):
        await refresh_node_search(
            engine.graph_repository, [two_engines.node], two_engines.provider, search=search
        )
    assert "changed_nodes_not_indexed" in [e["event"] for e in logs]
    stored = engine.graph_repository.get_node(two_engines.node)
    assert stored is not None and stored.embedding


async def test_embed_missing_embeds_each_missing_row_once_and_pushes_the_vectors(
    two_engines: SimpleNamespace,
) -> None:
    search = two_engines.engine.search_repository
    assert search.count_vectors("chunk") == 1 and search.count_vectors("node") == 1
    assert search.count_vectors("template") == 0
    made = len(two_engines.templates)
    assert made

    counts = await _run(two_engines)

    assert counts == EmbedMissingCounts(chunks=2, nodes=1, templates=made)
    assert sorted(two_engines.provider.texts) == sorted(
        ["Lise sings.", "Anna keeps bees in Lyon.", "Lise", *two_engines.templates]
    )
    assert search.count_vectors("template") == made
    assert search.count_vectors("chunk") == 3 and search.count_vectors("node") == 2
    assert _chunk(two_engines.engine, two_engines.lise)["embedding"] is not None
    assert await _run(two_engines) == EmbedMissingCounts(chunks=0, nodes=0, templates=0)


async def test_every_embedded_chunk_reads_as_embedded(two_engines: SimpleNamespace) -> None:
    storage = two_engines.engine.storage_adapter
    database = two_engines.engine.settings.current_database

    def unembedded(source_id: str) -> int:
        return storage.count_unembedded_chunks(source_id=source_id, database_name=database)

    assert unembedded(two_engines.pierre) == 0  # written by the engine, vector search on
    assert unembedded(two_engines.lise) == 1

    await _run(two_engines)

    assert unembedded(two_engines.lise) == 0


async def test_a_template_the_provider_cannot_embed_ends_the_run(
    two_engines: SimpleNamespace,
) -> None:
    class _NoVectorForTemplates(_RecordingProvider):
        async def embed(self, text: str) -> EmbedResult:
            result = await super().embed(text)
            return result.model_copy(update={"embedding": []})

    two_engines.engine.settings.batching.embedding_wave_size = 1

    counts = await _run(two_engines, provider=_NoVectorForTemplates())

    assert counts.templates == 0
    assert two_engines.engine.search_repository.count_vectors("template") == 0
    assert (await _run(two_engines)).templates == len(two_engines.templates)


async def test_a_committed_chunk_keeps_its_status(two_engines: SimpleNamespace) -> None:
    engine = two_engines.engine
    engine.storage_adapter.update_chunk_status(two_engines.anna, "committed")

    await _run(two_engines)

    chunk = _chunk(engine, two_engines.anna)
    assert chunk["status"] == "committed"
    assert chunk["embedding"] is not None


async def test_a_node_the_provider_cannot_embed_ends_the_run(
    two_engines: SimpleNamespace,
) -> None:
    class _NoVectorForLise(_RecordingProvider):
        async def batch_embed(self, texts: list[str], batch_size: int = 64) -> BatchEmbedResult:
            result = await super().batch_embed(texts, batch_size=batch_size)
            embeddings = [
                [] if t == "Lise" else v for t, v in zip(texts, result.embeddings, strict=True)
            ]
            return result.model_copy(update={"embeddings": embeddings})

    graph = two_engines.engine.graph_repository
    calls: list[str | None] = []
    original = graph.list_nodes_without_embeddings

    def _spy(*, after_id: str | None = None, limit: int) -> Any:
        calls.append(after_id)
        return original(after_id=after_id, limit=limit)

    two_engines.engine.settings.batching.embedding_wave_size = 1
    with patch.object(graph, "list_nodes_without_embeddings", _spy):
        await _run(two_engines, provider=_NoVectorForLise())

    lise = next(n for n in graph.list_nodes(include_embedding=True) if n.label == "Lise")
    assert not lise.embedding
    assert calls[0] is None
    assert calls[1:] == [lise.id]  # the cursor moved past Lise and the run ended


async def test_each_touched_source_is_pushed_once(
    two_engines: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chaoscypher_core.services.search.engine import embed_missing as module

    engine = two_engines.engine
    long_text = "\n\n".join(
        f"Paragraph {i}. Lise sang in Lyon, and the hall was full of people who had come "
        "to hear her; the evening went on, and the songs were long and slow." * 3
        for i in range(6)
    )
    source = await _remember(engine, long_text)
    engine.storage_adapter.session.execute(
        text("UPDATE document_chunks SET embedding = NULL WHERE source_id = :s"), {"s": source}
    )
    engine.storage_adapter.session.commit()
    _, total = engine.storage_adapter.get_chunks_by_source(source)
    assert total >= 2
    pushed: list[str] = []
    original = module.index_source_chunk_vectors

    def _count(adapter: Any, search: Any, source_id: str, *, page_size: int) -> int:
        pushed.append(source_id)
        return original(adapter, search, source_id, page_size=page_size)

    monkeypatch.setattr(module, "index_source_chunk_vectors", _count)
    engine.settings.batching.embedding_wave_size = 1

    counts = await _run(two_engines)

    assert counts.chunks == total + 2
    assert sorted(pushed) == sorted({source, two_engines.lise, two_engines.anna})


async def test_a_provider_error_mid_run_still_pushes_the_vectors_earlier_waves_stored(
    two_engines: SimpleNamespace,
) -> None:
    # a re-run selects only vector-less chunks, so wave 1's stored vector must be pushed now
    class _FailsOnSecondCall(_RecordingProvider):
        calls = 0

        async def batch_embed(self, texts: list[str], batch_size: int = 64) -> BatchEmbedResult:
            type(self).calls += 1
            if type(self).calls > 1:
                raise ConnectionError("embedder went away")
            return await super().batch_embed(texts, batch_size=batch_size)

    engine = two_engines.engine
    search = engine.search_repository
    engine.settings.batching.embedding_wave_size = 1
    assert search.count_vectors("chunk") == 1

    with pytest.raises(ConnectionError):
        await _run(two_engines, provider=_FailsOnSecondCall())

    assert search.count_vectors("chunk") == 2  # wave 1's chunk is in the index
    counts = await _run(two_engines)  # the re-run embeds and pushes what is left
    assert counts.chunks == 1
    assert search.count_vectors("chunk") == 3


LONG = "long " * 1000
"""5,000 characters, for a model that reads 2,048."""


async def test_a_text_longer_than_the_model_reads_is_skipped_and_named(
    two_engines: SimpleNamespace,
) -> None:
    """A long chunk, node and template in the middle: every other row gets its vector."""
    engine = two_engines.engine
    storage, search, graph = (
        engine.storage_adapter,
        engine.search_repository,
        engine.graph_repository,
    )
    chunk = _chunk(engine, two_engines.anna)["id"]
    storage.update_chunk(chunk, {"content": LONG})
    long_node = engine.add_node("Person", "Anna", properties={"definition": LONG}).id
    engine.add_node("Person", "Zoe")
    template = graph.list_templates(include_disabled_sources=True)[1]
    graph.update_template(template.id, {"description": LONG})
    engine.settings.batching.embedding_wave_size = 100
    small = _RecordingProvider()
    small.max_chars = 2048

    counts = await _run(two_engines, provider=small)

    assert (counts.chunks, counts.nodes) == (1, 2)
    assert counts.templates == len(two_engines.templates) - 1
    assert {(row.kind, row.id) for row in counts.skipped} == {
        ("chunk", chunk),
        ("node", long_node),
        ("template", template.id),
    }
    assert all(row.chars >= 5000 and "2,048 tokens" in row.reason for row in counts.skipped)
    assert search.count_vectors("node") == 3 and search.count_vectors("chunk") == 2
    # still found by its words, still without a vector, so the next run names it again
    assert long_node in [i for i, _ in search.keyword_search("Anna", item_type="node")]
    again = await _run(two_engines, provider=small)
    assert (again.chunks, again.nodes, again.templates) == (0, 0, 0)
    assert len(again.skipped) == 3
    # a model that reads it gives it its vector
    assert (await _run(two_engines)).skipped == ()


async def test_a_changed_node_that_became_too_long_loses_its_old_vector(
    two_engines: SimpleNamespace,
) -> None:
    engine, node = two_engines.engine, two_engines.node
    small = _RecordingProvider()
    small.max_chars = 5
    with capture_logs() as logs:
        embedded = await refresh_node_search(
            engine.graph_repository, [node], small, search=engine.search_repository
        )
    assert embedded == 0
    assert engine.search_repository.count_vectors("node") == 0
    assert not engine.graph_repository.get_node(node, include_embedding=True).embedding
    assert "texts_too_long_to_embed" in [e["event"] for e in logs]


async def test_a_rebuild_with_another_model_skips_the_long_rows_and_ends(
    two_engines: SimpleNamespace,
) -> None:
    """No old vector is left for a skipped row, and the next rebuild is not a full one."""
    engine = two_engines.engine
    await _run(two_engines)
    chunk = _chunk(engine, two_engines.anna)["id"]
    engine.storage_adapter.update_chunk(chunk, {"content": LONG})
    for source_id in (two_engines.anna, two_engines.lise, two_engines.pierre):
        engine.storage_adapter.update_source_columns(
            source_id=source_id,
            database_name=engine.settings.current_database,
            updates={"status": "committed"},
        )
    small = _RecordingProvider()
    small.max_chars = 2048
    indexing = IndexingService(
        repository=engine.storage_adapter, settings=engine.settings, embedding_service=small
    )
    service = SearchService(
        search_repository=engine.search_repository,
        graph_repository=engine.graph_repository,
        indexing_repository=engine.storage_adapter,
        source_repository=engine.storage_adapter,
        sources_repository=engine.storage_adapter,
        settings=engine.settings,
    )
    result = await service.rebuild_with_regeneration(indexing_service=indexing)
    assert result["regeneration_errors"] == 0
    assert [row.id for row in result["skipped_texts"]] == [chunk]
    assert "1 text was skipped (1 chunk): longer than" in result["message"]
    assert _chunk(engine, two_engines.anna)["embedding"] is None
    assert engine.search_repository.count_vectors("chunk") == 2
    assert not engine.search_repository.needs_full_reindex


async def test_a_memory_with_an_unreadable_chunk_is_stored_whole(tmp_path: Path) -> None:
    provider = _RecordingProvider()
    provider.max_chars = 400
    engine = _engine(tmp_path, vectors=True, provider=provider)
    try:
        words = "Anna keeps bees in Lyon. " * 40 + "\n\nLise sings."
        with capture_logs() as logs:
            source_id = await _remember(engine, words)
        source = engine.storage_adapter.get_source(source_id, engine.settings.current_database)
        assert source["status"] == "indexed"
        chunks, total = engine.storage_adapter.get_chunks_by_source(
            source_id, include_embeddings=True
        )
        assert source["chunk_count"] == total
        without = [c for c in chunks if c["embedding"] is None]
        assert without and all(len(c["content"]) > 400 for c in without)
        # nothing left to try again: the refusal would be the same
        assert (
            engine.storage_adapter.count_unembedded_chunks(
                source_id=source_id, database_name=engine.settings.current_database
            )
            == 0
        )
        assert source["embedding_chunk_failures"] == len(without)
        (told,) = [e for e in logs if e["event"] == "texts_too_long_to_embed"]
        assert "bees" not in str(told)
    finally:
        engine.close()
