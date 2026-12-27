# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Global Embedding Provider Factory - Singleton Pattern.

Provides a single global EmbeddingProviderProtocol instance that is
created once and reused for all embedding requests.

Architecture:
- One provider instance per process (cached)
- Provider created on first call via ``embedding_provider_for``: None with
  vector search off (``search.enable_vector_search``)
- Supports local, Ollama, OpenAI, and Gemini backends

Usage (Backend):
    from chaoscypher_core.repo_factories import get_embedding_service

    embedding_service = get_embedding_service()
    if embedding_service is not None:
        result = await embedding_service.embed("some text")
        embedding = result.embedding  # list[float]
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.adapters.embedding import embedding_provider_for
from chaoscypher_core.adapters.embedding.factory import provider_inputs


if TYPE_CHECKING:
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)

_embedding_service: EmbeddingProviderProtocol | None = None
_built_from: tuple[object, ...] | None = None


def get_embedding_service() -> EmbeddingProviderProtocol | None:
    """Get the singleton embedding provider instance, or None with vector search off.

    Creates the provider on first call using settings from
    the global configuration. The provider is created once and reused.
    With vector search off nothing is kept, so the first call after it is
    turned on builds the provider.

    Returns:
        Cached EmbeddingProviderProtocol instance; None means keyword-only
        (``require_embedding_provider`` turns it into ``VectorSearchOff``).

    Example:
        from chaoscypher_core.repo_factories import get_embedding_service

        service = get_embedding_service()
        if service is not None:
            result = await service.embed("text to embed")
            embedding = result.embedding  # list[float]

    """
    global _built_from, _embedding_service
    if _embedding_service is None:
        from chaoscypher_core.app_config import get_settings
        from chaoscypher_core.app_config.engine_factory import (
            build_engine_settings,
        )

        settings = get_settings()
        engine_settings = build_engine_settings(settings)
        _embedding_service = embedding_provider_for(engine_settings)
        _built_from = provider_inputs(engine_settings)
        if _embedding_service is not None:
            logger.info(
                "embedding_provider_singleton_created",
                provider=engine_settings.embedding.provider,
                model=engine_settings.embedding.model,
            )
    return _embedding_service


def invalidate_embedding_service() -> None:
    """Clear the cached embedding provider singleton.

    Call after embedding or search settings change so the next request
    creates a fresh provider with current settings.
    """
    global _built_from, _embedding_service
    _embedding_service = None
    _built_from = None
    logger.info("embedding_provider_cache_invalidated")


def embedding_service_state() -> tuple[EmbeddingProviderProtocol | None, tuple[object, ...] | None]:
    """The singleton as it stands, for :func:`restore_embedding_service`. Builds nothing."""
    return _embedding_service, _built_from


def restore_embedding_service(
    state: tuple[EmbeddingProviderProtocol | None, tuple[object, ...] | None],
) -> None:
    """Put back what :func:`embedding_service_state` returned.

    For a settings reload that failed: the handlers registered before it hold
    the old provider, and the rest of the process must embed with the same one.
    """
    global _built_from, _embedding_service
    _embedding_service, _built_from = state


def refresh_embedding_service(settings: EngineSettings) -> None:
    """Clear the singleton when ``settings`` would build another provider than the cached one.

    For a process that reloads its settings on every save: a save that
    leaves the embedder alone must not drop a loaded local model (over 1 GB).
    """
    if _embedding_service is not None and _built_from != provider_inputs(settings):
        invalidate_embedding_service()
