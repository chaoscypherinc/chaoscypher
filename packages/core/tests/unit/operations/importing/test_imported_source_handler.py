# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Unit tests for the imported-entity search-indexing handlers."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from chaoscypher_core.app_config import get_settings
from chaoscypher_core.constants import (
    OP_INDEX_IMPORTED_NODES,
    OP_INDEX_IMPORTED_SOURCE,
    OPERATION_QUEUE_ROUTING,
    QUEUE_LLM,
)
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.operations.importing.imported_source_handler import (
    handle_index_imported_nodes,
    handle_index_imported_source,
    node_ids_outside_sources,
)
from chaoscypher_core.testing.embedding import FakeEmbeddingProvider
from chaoscypher_core.utils.logging.privacy import text_is_private


def test_index_ops_routed_to_llm_queue() -> None:
    """Both index ops re-embed, so they must live on the LLM queue (CC044)."""
    assert OPERATION_QUEUE_ROUTING[OP_INDEX_IMPORTED_SOURCE] == QUEUE_LLM
    assert OPERATION_QUEUE_ROUTING[OP_INDEX_IMPORTED_NODES] == QUEUE_LLM


def _chunk_embedding_b64() -> str:
    vector = np.array([0.1, 0.2, 0.3], dtype=np.float32)
    return base64.b64encode(vector.tobytes()).decode("ascii")


def _node(node_id: str, *, embedding=None) -> SimpleNamespace:
    return SimpleNamespace(id=node_id, label=f"label-{node_id}", properties={}, embedding=embedding)


def _unpaused_adapter() -> MagicMock:
    """An adapter that reads as not paused.

    A bare MagicMock answers truthy for every attribute, so `check_paused`
    would classify it as paused and the handler would skip.
    """
    adapter = MagicMock()
    adapter.get_source.return_value = {"id": "src1", "is_paused": False}
    adapter.get_system_state.return_value = {"processing_paused": False}
    return adapter


def _service_with(*, nodes, vectors) -> tuple:
    """Build the (adapter, graph_repo, indexing_service, search_repo) mocks."""
    adapter = _unpaused_adapter()
    adapter.list_unembedded_chunks.return_value = [{"id": "c1", "content": "hello"}]
    # Content-free streaming fetch: (chunk_id, embedding) tuples only.
    adapter.iter_chunk_embeddings.return_value = [("c1", _chunk_embedding_b64())]

    graph_repo = MagicMock()
    graph_repo.list_nodes.return_value = nodes  # source path
    graph_repo.get_nodes_batch.return_value = nodes  # node-list path

    indexing_service = MagicMock()
    indexing_service.embed_chunks = AsyncMock(return_value=1)
    indexing_service.embedding_service.batch_embed = AsyncMock(
        return_value=SimpleNamespace(embeddings=vectors)
    )
    return adapter, graph_repo, indexing_service, MagicMock()


@pytest.mark.asyncio
async def test_handle_index_imported_source_embeds_then_indexes() -> None:
    """Happy path: nodes re-embedded + indexed, chunks embedded + vectors pushed."""
    dim = get_settings().search.vector_dimensions
    node = _node("n1", embedding=None)  # imported nodes arrive without a vector
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[node], vectors=[[0.1] * dim]
    )

    result = await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert result["success"] is True
    assert result["nodes_embedded"] == 1
    assert result["nodes_indexed"] == 1
    assert result["chunks_embedded"] == 1
    assert result["chunks_indexed"] == 1

    # The node was re-embedded and persisted in ONE batched write (not N
    # per-node update_node calls) BEFORE indexing, so vec_search_nodes is fresh.
    indexing_service.embedding_service.batch_embed.assert_awaited_once()
    graph_repo.update_node_embeddings_batch.assert_called_once_with({"n1": [0.1] * dim})
    graph_repo.update_node.assert_not_called()
    assert node.embedding == [0.1] * dim
    search_repo.index_nodes_batch.assert_called_once()
    # Chunks embedded + chunk vectors pushed (content-free) with item_type="chunk".
    indexing_service.embed_chunks.assert_awaited_once()
    adapter.iter_chunk_embeddings.assert_called_once()
    search_repo.index_embeddings_batch.assert_called_once()
    _, kwargs = search_repo.index_embeddings_batch.call_args
    assert kwargs["item_type"] == "chunk"
    assert adapter.update_source_columns.called


@pytest.mark.asyncio
async def test_an_import_with_no_provider_leaves_the_chunks_for_embed_missing() -> None:
    """Vector search off: the real IndexingService has no provider, so no chunk is embedded."""
    from chaoscypher_core.services.search.engine.index import IndexingService
    from chaoscypher_core.settings import EngineSettings

    adapter, graph_repo, _, search_repo = _service_with(nodes=[], vectors=[])
    indexing_service = IndexingService(
        repository=adapter, settings=EngineSettings(), embedding_service=None
    )

    result = await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert result["success"] is True
    assert result["chunks_embedded"] == 0
    adapter.update_chunk_embeddings_batch.assert_not_called()
    assert adapter.update_source_columns.called  # still finalized
    (updates,) = [
        c.kwargs["updates"]
        for c in adapter.update_source_columns.call_args_list
        if "indexing_complete" in c.kwargs.get("updates", {})
    ]
    assert updates["embedding_model"] == "none"  # as the CLI's keyword-only index records
    assert updates["embedding_dimensions"] == 0


@pytest.mark.asyncio
async def test_nodes_with_valid_vectors_are_not_reembedded() -> None:
    """Idempotent re-run: a node that already has a right-dim vector is skipped."""
    dim = get_settings().search.vector_dimensions
    node = _node("n1", embedding=[0.5] * dim)  # already embedded (e.g. a retry)
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[node], vectors=[[0.1] * dim]
    )

    result = await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert result["nodes_embedded"] == 0
    indexing_service.embedding_service.batch_embed.assert_not_awaited()
    graph_repo.update_node_embeddings_batch.assert_not_called()
    assert node.embedding == [0.5] * dim  # untouched
    search_repo.index_nodes_batch.assert_called_once()  # still indexed
    assert adapter.update_source_columns.called


@pytest.mark.asyncio
async def test_failed_vector_pushes_queue_sweep_retry_and_degrade() -> None:
    """A failed node/chunk vector push must not finalize as ``indexed``.

    The search sweep only repairs rows in ``pending_search_index``, so the
    handler must enqueue them (and mark ``degraded``) — otherwise the source
    is permanently missing from semantic search behind a green badge.
    """
    dim = get_settings().search.vector_dimensions
    node = _node("n1", embedding=[0.5] * dim)
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[node], vectors=[[0.1] * dim]
    )
    search_repo.index_nodes_batch.side_effect = RuntimeError("database is locked")
    search_repo.index_embeddings_batch.side_effect = RuntimeError("database is locked")

    result = await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert result["success"] is True
    adapter.enqueue_pending_search_index.assert_called_once_with(
        rows=[
            {"item_id": "n1", "kind": "node", "source_id": "src1"},
            {"item_id": "src1", "kind": "chunk", "source_id": "src1"},
        ]
    )
    statuses = [
        c.kwargs["updates"]["vector_indexing_status"]
        for c in adapter.update_source_columns.call_args_list
        if "vector_indexing_status" in c.kwargs["updates"]
    ]
    assert statuses == ["degraded"]


@pytest.mark.asyncio
async def test_successful_vector_pushes_queue_nothing() -> None:
    """The happy path writes no retry rows and finalizes ``indexed``."""
    dim = get_settings().search.vector_dimensions
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[_node("n1", embedding=[0.5] * dim)], vectors=[[0.1] * dim]
    )

    await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    adapter.enqueue_pending_search_index.assert_not_called()
    statuses = [
        c.kwargs["updates"]["vector_indexing_status"]
        for c in adapter.update_source_columns.call_args_list
        if "vector_indexing_status" in c.kwargs["updates"]
    ]
    assert statuses == ["indexed"]


@pytest.mark.asyncio
async def test_handle_index_imported_source_requires_source_id() -> None:
    """A missing/non-string source_id is a ValidationError on ``source_id``."""
    with pytest.raises(ValidationError) as exc_info:
        await handle_index_imported_source(
            data={},
            source_repository=MagicMock(),
            graph_repository=MagicMock(),
            indexing_service=MagicMock(),
            search_repository=MagicMock(),
        )
    assert exc_info.value.field == "source_id"


@pytest.mark.asyncio
async def test_handle_index_imported_source_degrades_without_search_repo() -> None:
    """No search repository → degrade (don't claim 'indexed'), don't embed."""
    indexing_service = MagicMock()
    indexing_service.embed_chunks = AsyncMock()

    result = await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=_unpaused_adapter(),
        graph_repository=MagicMock(),
        indexing_service=indexing_service,
        search_repository=None,
        metadata={"database_name": "default"},
    )

    assert result["success"] is False
    assert result["reason"] == "no_search_repository"
    indexing_service.embed_chunks.assert_not_awaited()


# ---------------------------------------------------------------------------
# handle_index_imported_nodes — knowledge-only (lexicon / CLI) path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_handle_index_imported_nodes_reembeds_and_indexes() -> None:
    """Node-list path: nodes fetched by id, re-embedded, and indexed (no chunks)."""
    dim = get_settings().search.vector_dimensions
    node = _node("n1", embedding=None)
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[node], vectors=[[0.2] * dim]
    )

    result = await handle_index_imported_nodes(
        data={"node_ids": ["n1"]},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert result["success"] is True
    assert result["nodes_indexed"] == 1
    assert result["nodes_embedded"] == 1
    graph_repo.get_nodes_batch.assert_called_once_with(["n1"])
    graph_repo.update_node_embeddings_batch.assert_called_once_with({"n1": [0.2] * dim})
    search_repo.index_nodes_batch.assert_called_once()
    # Knowledge-only: no chunk work, no source-status write.
    indexing_service.embed_chunks.assert_not_awaited()
    adapter.update_source_columns.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("reembed", [False, True])
async def test_handle_index_imported_nodes_embeds_again_only_when_asked(reembed: bool) -> None:
    """A changed node still has the vector of its old text: ``reembed`` replaces it."""
    dim = get_settings().search.vector_dimensions
    node = _node("n1", embedding=[0.1] * dim)
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[node], vectors=[[0.2] * dim]
    )

    result = await handle_index_imported_nodes(
        data={"node_ids": ["n1"], "reembed": reembed},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert result["nodes_embedded"] == (1 if reembed else 0)
    assert node.embedding == [0.2 if reembed else 0.1] * dim


@pytest.mark.asyncio
async def test_handle_index_imported_nodes_requires_node_ids() -> None:
    """A missing/non-list node_ids is a ValidationError on ``node_ids``."""
    with pytest.raises(ValidationError) as exc_info:
        await handle_index_imported_nodes(
            data={"node_ids": "n1"},
            source_repository=MagicMock(),
            graph_repository=MagicMock(),
            indexing_service=MagicMock(),
            search_repository=MagicMock(),
        )
    assert exc_info.value.field == "node_ids"


@pytest.mark.asyncio
async def test_handle_index_imported_nodes_empty_is_noop_success() -> None:
    """An empty node list is a no-op success (nothing to index)."""
    graph_repo = MagicMock()
    result = await handle_index_imported_nodes(
        data={"node_ids": []},
        source_repository=MagicMock(),
        graph_repository=graph_repo,
        indexing_service=MagicMock(),
        search_repository=MagicMock(),
        metadata={"database_name": "default"},
    )
    assert result == {"success": True, "nodes_indexed": 0, "nodes_embedded": 0}
    graph_repo.get_nodes_batch.assert_not_called()


def test_nodes_outside_sources_reads_membership() -> None:
    """A node a listed source attests is that source's, wherever it is homed (#795, D7)."""
    nodes = [
        SimpleNamespace(id="merged", source_id="other", member_source_ids=["mine", "other"]),
        SimpleNamespace(id="homed", source_id="mine", member_source_ids=["mine"]),
        SimpleNamespace(id="foreign", source_id="other", member_source_ids=["other"]),
        SimpleNamespace(id="unsourced", source_id=None, member_source_ids=[]),
    ]
    repo = MagicMock()
    repo.get_nodes_batch.return_value = nodes

    assert node_ids_outside_sources(repo, [n.id for n in nodes], ["mine"]) == [
        "foreign",
        "unsourced",
    ]


@pytest.mark.asyncio
async def test_an_imported_source_keeps_its_chunks_status() -> None:
    """The source arrives committed: embedding its chunks does not send them back to indexed."""
    dim = get_settings().search.vector_dimensions
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[_node("n1")], vectors=[[0.1] * dim]
    )

    await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert indexing_service.embed_chunks.await_args.kwargs["chunk_status"] is None


@pytest.mark.parametrize("source_type", ["memory", "text", None])
async def test_an_imported_memory_is_embedded_as_private_text(source_type: str | None) -> None:
    """A memory pack's chunks and nodes: their vectors are not cached, a document's are."""
    dim = get_settings().search.vector_dimensions
    adapter, graph_repo, indexing_service, search_repo = _service_with(
        nodes=[_node("n1")], vectors=[]
    )
    adapter.get_source.return_value = {"id": "src1", "source_type": source_type}
    private: dict[str, bool] = {}

    async def embed_nodes(texts: list[str]) -> SimpleNamespace:
        private["nodes"] = text_is_private()
        return SimpleNamespace(embeddings=[[0.1] * dim for _ in texts])

    async def embed_chunks(**_kwargs: object) -> int:
        private["chunks"] = text_is_private()
        return 1

    indexing_service.embedding_service.batch_embed = embed_nodes
    indexing_service.embed_chunks = embed_chunks

    result = await handle_index_imported_source(
        data={"source_id": "src1"},
        source_repository=adapter,
        graph_repository=graph_repo,
        indexing_service=indexing_service,
        search_repository=search_repo,
        metadata={"database_name": "default"},
    )

    assert (result["nodes_embedded"], result["chunks_embedded"]) == (1, 1)
    assert private == dict.fromkeys(("nodes", "chunks"), source_type == "memory")
    assert not text_is_private()


@pytest.mark.asyncio
async def test_one_node_too_long_for_the_model_does_not_cost_the_pack_its_vectors() -> None:
    dim = get_settings().search.vector_dimensions
    nodes = [_node(f"n{i}") for i in range(5)]
    nodes[2].properties = {"definition": "long " * 1000}
    adapter, graph_repo, indexing_service, search_repo = _service_with(nodes=nodes, vectors=[])
    indexing_service.embedding_service = FakeEmbeddingProvider(dimensions=dim, max_chars=2048)

    with patch("chaoscypher_core.services.embedding_skips.event_bus") as bus:
        result = await handle_index_imported_source(
            data={"source_id": "src1"},
            source_repository=adapter,
            graph_repository=graph_repo,
            indexing_service=indexing_service,
            search_repository=search_repo,
            metadata={"database_name": "default"},
        )

    assert (result["success"], result["nodes_embedded"], result["skipped_too_long"]) == (True, 4, 1)
    (updates,) = graph_repo.update_node_embeddings_batch.call_args.args
    assert sorted(updates) == ["n0", "n1", "n3", "n4"]
    assert "1 text was skipped (1 node): longer than" in bus.emit.call_args.kwargs["action"]
