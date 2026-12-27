# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Search API Endpoints.

GET  /api/v1/search - Unified search (keyword, semantic, hybrid)
GET  /api/v1/search/stats - Index stats
GET  /api/v1/search/indexes/status - Index rebuild status
POST /api/v1/search/indexes - Rebuild search indexes (auto-detects regeneration need)
POST /api/v1/search/embeddings - Generate embeddings for nodes.
"""

import asyncio
import threading
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from chaoscypher_core.app_config import Settings, get_settings
from chaoscypher_core.exceptions import ConflictError
from chaoscypher_core.models import SearchMode
from chaoscypher_core.repo_factories import get_search_repository
from chaoscypher_core.repo_factories.search_factory import invalidate_search_repository
from chaoscypher_cortex.features.search.models import (
    GenerateEmbeddingsResponse,
    IndexStatusResponse,
    QueuedRebuildResponse,
    RebuildIndexResponse,
    SearchResponse,
    SearchStatistics,
)
from chaoscypher_cortex.features.search.service import SearchService
from chaoscypher_cortex.shared.api.dependencies import (
    LimitParam,
)
from chaoscypher_cortex.shared.api.responses import (
    AUTH_ERROR_RESPONSES,
    COMMON_ERROR_RESPONSES,
    CONFLICT_RESPONSE,
    SERVICE_UNAVAILABLE_RESPONSE,
    ErrorDetail,
)
from chaoscypher_cortex.shared.auth.dependencies import CurrentUsername
from chaoscypher_cortex.shared.repositories.bundle import (
    RepositoryBundle,
    get_repositories,
)
from chaoscypher_cortex.shared.service_factory import ServiceFactory


logger = structlog.get_logger(__name__)

router = APIRouter()


def get_search_service(
    repos: Annotated[RepositoryBundle, Depends(get_repositories)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SearchService:
    """Create SearchService with RepositoryBundle."""
    return SearchService(
        search_repository=repos.search,
        graph_repository=repos.graph,
        indexing_repository=repos.adapter,
        source_repository=repos.adapter,
        sources_repository=repos.adapter,
        settings=settings,
    )


@router.get(
    "",
    response_model=SearchResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **CONFLICT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def search(
    _: CurrentUsername,
    search_service: Annotated[SearchService, Depends(get_search_service)],
    limit: LimitParam,
    q: str = Query(..., description="Search query string"),
    search_type: SearchMode = Query("keyword", description="Search type"),
) -> SearchResponse:
    """Unified search endpoint supporting multiple search strategies.

    **Query Parameters:**
    - `q`: Search query string (required)
    - `search_type`: Search type - keyword (full-text), semantic (vector), or hybrid (rankings fused)
    - `limit`: Maximum results

    **Search Types:**
    - **keyword**: Full-text keyword search
    - **semantic**: Vector similarity search using embeddings
    - **hybrid**: Runs a keyword arm over nodes and over chunks and a semantic
      arm, and fuses their rankings by reciprocal rank (a result ranked first in
      every arm scores 1.0, so the score is a fused rank score, not a BM25 or cosine
      value); queries under 3 characters, any search error, and vector search
      switched off fall back to keyword-only

    **Errors:** 409 for ``semantic`` with vector search off
    (``search.enable_vector_search``).

    **Returns:**
    - List of search results with nodes and relevance scores
    """
    try:
        return await search_service.search(q, limit=limit, search_type=search_type)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ErrorDetail(code="VALIDATION_FAILED", message=str(exc)).model_dump(),
        ) from exc


@router.get(
    "/stats",
    response_model=SearchStatistics,
    responses={
        **COMMON_ERROR_RESPONSES,
    },
)
async def get_search_stats(
    _: CurrentUsername,
    search_service: Annotated[SearchService, Depends(get_search_service)],
) -> SearchStatistics:
    """Get search index stats.

    **Returns:**
    - Fulltext index document count
    - Vector index size
    - Vector dimension
    """
    return search_service.get_stats()


@router.get(
    "/indexes/status",
    response_model=IndexStatusResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
    },
)
async def get_index_status(
    _: CurrentUsername,
    settings: Annotated[Settings, Depends(get_settings)],
) -> IndexStatusResponse:
    """Check if search indexes need rebuilding.

    Returns the current state of the search index including
    whether a full reindex is needed (model/dimension change detected).
    """
    search_repo = get_search_repository(database_name=settings.current_database)
    stats = search_repo.get_index_stats()
    return IndexStatusResponse(
        needs_rebuild=search_repo.needs_full_reindex,
        embedding_model=search_repo.embedding_model,
        vector_dimensions=search_repo.vector_dim,
        **stats,
    )


_REBUILD_LOCK = threading.Lock()
"""Held while a fast-path rebuild runs in this process, by the thread that runs it."""


def _rebuild_and_release(database_name: str) -> RebuildIndexResponse:
    """Rebuild the indexes on this thread's own session, then release the lock.

    The request that asked can be cancelled while this runs, and its session
    and adapters are closed then. So the thread shares nothing with it: the
    session, the adapter and ``_REBUILD_LOCK`` (taken by the caller) are the
    thread's, and end with the rebuild.
    """
    try:
        with ServiceFactory(database_name) as factory:
            result = factory.search_service().rebuild_indexes()
        # The next request uses a repository over the fresh index.
        invalidate_search_repository()
        return result
    except Exception:
        # Logged here: after a cancel nobody is left to read the exception.
        logger.exception("search_index_rebuild_failed", database=database_name)
        raise
    finally:
        _REBUILD_LOCK.release()


async def _run_rebuild(database_name: str) -> RebuildIndexResponse:
    """Run one rebuild off the event loop, or refuse when one is running.

    Raises:
        ConflictError: A rebuild is already running in this process.
    """
    if not _REBUILD_LOCK.acquire(blocking=False):
        msg = "A rebuild is already running. Try again when it has finished."
        raise ConflictError(msg)
    try:
        # ``run_in_executor`` and not ``to_thread``, which copies the request's
        # context: the adapter cleanup at the end of the request would then
        # disconnect the thread's adapter too.
        rebuild = asyncio.get_running_loop().run_in_executor(
            None, _rebuild_and_release, database_name
        )
    except BaseException:
        _REBUILD_LOCK.release()
        raise
    # Shielded: cancelling the request must not cancel a rebuild still waiting
    # for a thread, which would leave the lock held for good.
    return await asyncio.shield(rebuild)


@router.post("/indexes")
async def rebuild_search_indexes(
    _: CurrentUsername,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> RebuildIndexResponse | QueuedRebuildResponse:
    """Rebuild search indexes.

    Auto-detects whether embeddings need regeneration:
    - If model/dimensions changed: queues full regeneration (ops queue), returns 202
    - Otherwise: fast rebuild from stored embeddings, returns 200 when it is done
      (409 when one is already running)

    **Use Cases:**
    - After bulk imports
    - When index is corrupted
    - After changing embedding model or dimensions
    """
    search_repo = get_search_repository(database_name=settings.current_database)

    if search_repo.needs_full_reindex:
        from chaoscypher_core.operations.queue_utils import (
            queue_rebuild_search_indexes,
        )

        task_id = await queue_rebuild_search_indexes(
            database_name=settings.current_database,
            regenerate=True,
            priority=settings.priorities.background,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        return QueuedRebuildResponse(task_id=task_id)

    # Fast path: rebuild from stored embeddings (no queue needed). It reads every
    # node and chunk with its embedding, so it runs off the event loop: inline it
    # stalled every other /api/ request until it finished.
    return await _run_rebuild(settings.current_database)


@router.post(
    "/embeddings",
    response_model=GenerateEmbeddingsResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **CONFLICT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def generate_embeddings(
    _: CurrentUsername,
    search_service: Annotated[SearchService, Depends(get_search_service)],
) -> GenerateEmbeddingsResponse:
    """Generate embeddings for all nodes that don't have them.

    **RESTful Design:**
    - POST /embeddings creates embeddings for nodes
    - This is a resource creation operation for embedding resources

    **Process:**
    1. Find all nodes without embeddings
    2. Embed them in waves — one batched provider call per wave
    3. Persist and index each wave in one transaction, so a provider
       failure part-way through keeps the waves already written and a
       repeated call resumes from there

    **Use Cases:**
    - Existing nodes created before auto-embedding was enabled
    - Nodes imported from external sources without embeddings

    **Note:**
    - Processing is synchronous: the request completes only once every
      pending node has been embedded and persisted, so the connection is
      held for the full run. There is no background job to poll.

    **Errors:** 409 when nodes need an embedding and vector search is off.

    **Returns:**
    - Total nodes in graph
    - Number of nodes embedded (and how many failed, in the message)
    - The nodes skipped because their text is longer than the model may read
    - Success status
    """
    # Note: trigger_service is not yet available in VSA
    # This will be wired up when triggers feature is enhanced
    return await search_service.generate_embeddings(trigger_service=None)
