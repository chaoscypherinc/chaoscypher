# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for search API handler logic.

Verifies that each handler calls the correct SearchService method with
the correct arguments and transforms the response correctly. FastAPI DI
is bypassed by passing the service mock directly as a function argument.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from chaoscypher_core.database.adapter_factory import _request_adapters
from chaoscypher_core.exceptions import ConflictError
from chaoscypher_cortex.features.search import api as search_api
from chaoscypher_cortex.features.search.api import (
    generate_embeddings,
    get_index_status,
    get_search_stats,
    rebuild_search_indexes,
    search,
)
from chaoscypher_cortex.features.search.models import (
    GenerateEmbeddingsResponse,
    QueuedRebuildResponse,
    RebuildIndexResponse,
    SearchResponse,
    SearchStatistics,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _empty_search_response(search_type: str = "keyword") -> SearchResponse:
    """Return an empty SearchResponse of the given type."""
    return SearchResponse(data=[], type=search_type)  # type: ignore[arg-type]


def _fake_settings(min_similarity: float = 0.6) -> MagicMock:
    """Return a MagicMock settings object with search.min_similarity_threshold."""
    settings = MagicMock()
    settings.search.min_similarity_threshold = min_similarity
    settings.priorities.background = 50
    settings.current_database = "default"
    return settings


# ---------------------------------------------------------------------------
# TestSearch
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestSearch:
    """Tests for the search handler.

    The unified ``search`` handler now delegates the full mode-dispatch
    (keyword / semantic / hybrid) to ``SearchService.search``; the route
    no longer touches ``settings`` or builds an embedding callback. We
    just verify the handler hands ``q``, ``limit``, and ``search_type``
    to the service.
    """

    @pytest.mark.asyncio
    async def test_keyword_search_delegates_to_service(self) -> None:
        """Route forwards keyword search to ``service.search``."""
        mock_service = MagicMock()
        mock_service.search = AsyncMock(return_value=_empty_search_response("keyword"))

        response = await search(
            _="test-user",
            search_service=mock_service,
            limit=10,
            q="hello",
            search_type="keyword",
        )

        mock_service.search.assert_awaited_once_with("hello", limit=10, search_type="keyword")
        assert response.type == "keyword"

    @pytest.mark.asyncio
    async def test_semantic_search_delegates_to_service(self) -> None:
        """Route forwards semantic search to ``service.search``."""
        mock_service = MagicMock()
        mock_service.search = AsyncMock(return_value=_empty_search_response("semantic"))

        response = await search(
            _="test-user",
            search_service=mock_service,
            limit=5,
            q="query",
            search_type="semantic",
        )

        mock_service.search.assert_awaited_once_with("query", limit=5, search_type="semantic")
        assert response.type == "semantic"

    @pytest.mark.asyncio
    async def test_hybrid_search_delegates_to_service(self) -> None:
        """Route forwards hybrid search to ``service.search``."""
        mock_service = MagicMock()
        mock_service.search = AsyncMock(return_value=_empty_search_response("hybrid"))

        await search(
            _="test-user",
            search_service=mock_service,
            limit=8,
            q="query",
            search_type="hybrid",
        )

        mock_service.search.assert_awaited_once_with("query", limit=8, search_type="hybrid")


# ---------------------------------------------------------------------------
# TestGetSearchStats
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestGetSearchStats:
    """Tests for the get_search_stats handler."""

    @pytest.mark.asyncio
    async def test_returns_stats_from_service(self) -> None:
        """get_search_stats delegates to service.get_stats()."""
        mock_service = MagicMock()
        mock_service.get_stats.return_value = SearchStatistics(
            fulltext_doc_count=10,
            vector_index_size=20,
            vector_dimension=768,
        )

        response = await get_search_stats(_="test-user", search_service=mock_service)

        mock_service.get_stats.assert_called_once_with()
        assert response.fulltext_doc_count == 10
        assert response.vector_index_size == 20
        assert response.vector_dimension == 768


# ---------------------------------------------------------------------------
# TestGetIndexStatus
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestGetIndexStatus:
    """Tests for the get_index_status handler."""

    @pytest.mark.asyncio
    async def test_returns_rebuild_flag_and_index_metadata(self) -> None:
        """get_index_status merges repo stats with needs_rebuild/model fields."""
        mock_repo = MagicMock()
        mock_repo.get_index_stats.return_value = {
            "fulltext": {"document_count": 5},
            "vector": {"vector_count": 4, "dimensions": 768},
        }
        mock_repo.needs_full_reindex = False
        mock_repo.embedding_model = "nomic-embed-text"
        mock_repo.vector_dim = 768

        with patch(
            "chaoscypher_cortex.features.search.api.get_search_repository",
            return_value=mock_repo,
        ):
            response = await get_index_status(_="test-user", settings=_fake_settings())

        assert response.needs_rebuild is False
        assert response.embedding_model == "nomic-embed-text"
        assert response.vector_dimensions == 768
        assert response.fulltext == {"document_count": 5}
        assert response.vector == {"vector_count": 4, "dimensions": 768}


# ---------------------------------------------------------------------------
# TestRebuildSearchIndexes
# ---------------------------------------------------------------------------


class _RebuildWorld:
    """Stands in for ``ServiceFactory``: a rebuild that waits until it may finish."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.may_finish = threading.Event()
        self.error: Exception | None = None
        self.databases: list[str] = []
        self.threads: list[int] = []
        self.request_adapters_seen: list[Any] = []
        self.most_at_once = 0
        self.invalidated = MagicMock()
        self._running = 0

    def factory(self, database_name: str) -> MagicMock:
        self.databases.append(database_name)
        self.request_adapters_seen.append(_request_adapters.get(None))
        factory = MagicMock()
        factory.__enter__.return_value = factory
        factory.__exit__.return_value = False
        factory.search_service.return_value.rebuild_indexes.side_effect = self._rebuild
        return factory

    def _rebuild(self) -> RebuildIndexResponse:
        self._running += 1
        self.most_at_once = max(self.most_at_once, self._running)
        self.threads.append(threading.get_ident())
        self.started.set()
        try:
            assert self.may_finish.wait(5)
            if self.error is not None:
                raise self.error
        finally:
            self._running -= 1
        return RebuildIndexResponse(
            success=True, total_nodes=0, nodes_with_embeddings=0, chunks_indexed=0, message=""
        )


@pytest.fixture
def rebuild_world() -> Iterator[_RebuildWorld]:
    world = _RebuildWorld()
    repo = MagicMock()
    repo.needs_full_reindex = False
    with (
        patch.object(search_api, "get_search_repository", return_value=repo),
        patch.object(search_api, "ServiceFactory", side_effect=world.factory),
        patch.object(search_api, "invalidate_search_repository", world.invalidated),
    ):
        yield world
        world.may_finish.set()


async def _post_rebuild() -> RebuildIndexResponse | QueuedRebuildResponse:
    return await rebuild_search_indexes(
        _="test-user", response=MagicMock(), settings=_fake_settings()
    )


@pytest.mark.unit
class TestRebuildSearchIndexes:
    """Tests for the rebuild_search_indexes handler."""

    @pytest.mark.asyncio
    async def test_fast_rebuild_runs_on_its_own_thread_and_session(
        self, rebuild_world: _RebuildWorld
    ) -> None:
        """Off the loop (inline it stalled every request), and owning its adapter.

        The adapter must not be in the request's cleanup list: the request can end
        first, and its cleanup would disconnect the adapter under the rebuild.
        """
        request_adapters: list[Any] = []
        token = _request_adapters.set(request_adapters)
        rebuild_world.may_finish.set()
        try:
            response = await _post_rebuild()
        finally:
            _request_adapters.reset(token)

        assert isinstance(response, RebuildIndexResponse)
        assert response.success is True
        assert rebuild_world.databases == ["default"]
        assert rebuild_world.threads[0] != threading.get_ident()
        assert rebuild_world.request_adapters_seen == [None]
        assert rebuild_world.invalidated.call_count == 1

    @pytest.mark.asyncio
    async def test_a_second_rebuild_is_refused_while_one_runs(
        self, rebuild_world: _RebuildWorld
    ) -> None:
        first = asyncio.create_task(_post_rebuild())
        await asyncio.to_thread(rebuild_world.started.wait, 5)

        with pytest.raises(ConflictError, match="already running"):
            await _post_rebuild()

        rebuild_world.may_finish.set()
        await first
        await _post_rebuild()  # free again
        assert len(rebuild_world.threads) == 2
        assert rebuild_world.most_at_once == 1

    @pytest.mark.asyncio
    async def test_a_cancelled_request_keeps_the_lock_until_its_rebuild_ends(
        self, rebuild_world: _RebuildWorld
    ) -> None:
        first = asyncio.create_task(_post_rebuild())
        await asyncio.to_thread(rebuild_world.started.wait, 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

        with pytest.raises(ConflictError):
            await _post_rebuild()

        rebuild_world.may_finish.set()
        assert await asyncio.to_thread(search_api._REBUILD_LOCK.acquire, True, 5)
        search_api._REBUILD_LOCK.release()
        await _post_rebuild()
        assert rebuild_world.most_at_once == 1

    @pytest.mark.asyncio
    async def test_a_request_cancelled_before_a_thread_is_free_does_not_hold_the_lock(
        self, rebuild_world: _RebuildWorld
    ) -> None:
        """A cancelled queued job would never run, so nothing would release the lock."""
        loop = asyncio.get_running_loop()
        blocker = threading.Event()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        busy = loop.run_in_executor(None, blocker.wait, 5)
        rebuild_world.may_finish.set()

        waiting = asyncio.create_task(_post_rebuild())
        await asyncio.sleep(0.01)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        blocker.set()
        await busy

        assert await asyncio.to_thread(search_api._REBUILD_LOCK.acquire, True, 5)
        search_api._REBUILD_LOCK.release()
        assert len(rebuild_world.threads) == 1

    @pytest.mark.asyncio
    async def test_a_failed_rebuild_releases_the_lock(self, rebuild_world: _RebuildWorld) -> None:
        rebuild_world.may_finish.set()
        rebuild_world.error = RuntimeError("disk full")
        with pytest.raises(RuntimeError, match="disk full"):
            await _post_rebuild()

        rebuild_world.error = None
        assert isinstance(await _post_rebuild(), RebuildIndexResponse)

    @pytest.mark.asyncio
    async def test_queues_regeneration_when_reindex_needed(self) -> None:
        """rebuild_search_indexes queues task and returns QueuedRebuildResponse."""
        mock_repo = MagicMock()
        mock_repo.needs_full_reindex = True

        mock_service = MagicMock()
        mock_queue = AsyncMock(return_value="task-123")

        with (
            patch(
                "chaoscypher_cortex.features.search.api.get_search_repository",
                return_value=mock_repo,
            ),
            patch(
                "chaoscypher_core.operations.queue_utils.queue_rebuild_search_indexes",
                mock_queue,
            ),
        ):
            fake_response = MagicMock()
            response = await rebuild_search_indexes(
                _="test-user",
                response=fake_response,
                settings=_fake_settings(),
            )

        assert isinstance(response, QueuedRebuildResponse)
        assert response.task_id == "task-123"
        assert fake_response.status_code == 202
        mock_queue.assert_awaited_once_with(database_name="default", regenerate=True, priority=50)
        mock_service.rebuild_indexes.assert_not_called()


# ---------------------------------------------------------------------------
# TestGenerateEmbeddings
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestGenerateEmbeddingsHandler:
    """Tests for the generate_embeddings handler."""

    @pytest.mark.asyncio
    async def test_delegates_to_service_with_no_trigger(self) -> None:
        """generate_embeddings calls service.generate_embeddings(trigger_service=None)."""
        mock_service = MagicMock()
        mock_service.generate_embeddings = AsyncMock(
            return_value=GenerateEmbeddingsResponse(
                success=True,
                total_nodes=3,
                processed_count=2,
                message="Generated embeddings for 2 nodes",
            )
        )

        response = await generate_embeddings(
            _="test-user",
            search_service=mock_service,
        )

        mock_service.generate_embeddings.assert_awaited_once_with(trigger_service=None)
        assert response.success is True
        assert response.processed_count == 2
        assert response.total_nodes == 3

    @pytest.mark.asyncio
    async def test_returns_zero_when_all_nodes_have_embeddings(self) -> None:
        """generate_embeddings forwards processed_count=0 from the service."""
        mock_service = MagicMock()
        mock_service.generate_embeddings = AsyncMock(
            return_value=GenerateEmbeddingsResponse(
                success=True,
                total_nodes=5,
                processed_count=0,
                message="All nodes already have embeddings",
            )
        )

        response = await generate_embeddings(
            _="test-user",
            search_service=mock_service,
        )

        assert response.processed_count == 0
        assert "already have embeddings" in response.message


# ---------------------------------------------------------------------------
# TestSearchInvalidType
# ---------------------------------------------------------------------------


@pytest.mark.unit
class TestSearchInvalidType:
    """Tests for the search handler with an invalid search_type value."""

    @pytest.mark.asyncio
    async def test_raises_400_for_unknown_search_type(self) -> None:
        """Raise HTTP 400 when service.search rejects the search_type."""
        mock_service = MagicMock()
        mock_service.search = AsyncMock(side_effect=ValueError("Unknown search_type 'bogus'"))

        with pytest.raises(HTTPException) as exc_info:
            await search(
                _="test-user",
                search_service=mock_service,
                limit=10,
                q="hello",
                search_type="bogus",  # type: ignore[arg-type]
            )

        assert exc_info.value.status_code == 400
