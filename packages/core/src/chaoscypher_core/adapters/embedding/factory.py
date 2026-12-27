# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Embedding provider factory.

Creates the appropriate embedding provider based on EngineSettings configuration.
Reads ``settings.embedding.provider`` to select the concrete implementation and
wires constructor arguments from the relevant settings groups.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.adapters.embedding._retry import retry_args
from chaoscypher_core.adapters.embedding.gemini_provider import GeminiEmbeddingProvider
from chaoscypher_core.adapters.embedding.local_provider import LocalEmbeddingProvider
from chaoscypher_core.adapters.embedding.models import ModelValidationResult
from chaoscypher_core.adapters.embedding.ollama_provider import OllamaEmbeddingProvider
from chaoscypher_core.adapters.embedding.openai_provider import OpenAIEmbeddingProvider
from chaoscypher_core.cache.wiring import digest_build_resolver, wrap_embedding
from chaoscypher_core.embedding_registry import get_curated_dimensions
from chaoscypher_core.exceptions import VectorSearchOff
from chaoscypher_core.utils.ollama_auth import ollama_auth, ollama_keys


if TYPE_CHECKING:
    import httpx

    from chaoscypher_core.app_config import Settings
    from chaoscypher_core.cache.build import BuildResolver
    from chaoscypher_core.ports.embedding import EmbeddingProviderProtocol
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)

_CLOUD_PROVIDERS = ("openai", "gemini")


def resolve_ollama_base_url(settings: EngineSettings) -> str:
    """Resolve the Ollama base URL for embedding requests.

    Priority:
    1. ``settings.embedding.ollama_api_base`` (explicit embedding-only override)
    2. Matching instance from ``settings.llm.ollama_instances`` (by id)
    3. ``settings.llm.primary_ollama_url`` (first enabled instance)

    Args:
        settings: Full engine settings.

    Returns:
        Ollama server base URL string.

    """
    if settings.embedding.ollama_api_base:
        return settings.embedding.ollama_api_base

    instance_id = settings.embedding.ollama_instance_id
    for instance in settings.llm.ollama_instances:
        if instance.id == instance_id and instance.base_url:
            return instance.base_url

    return settings.llm.primary_ollama_url


def ollama_embedding_build(
    base_url: str, model: str, *, timeout: float | None = None, auth: httpx.Auth | None = None
) -> BuildResolver:
    """A resolver of the Ollama embedder's model build (its digest and server version).

    The completion cache's digest step
    (:func:`~chaoscypher_core.cache.wiring.digest_build_resolver`), bound to
    the embedder's model: one rule for a chat and an embedding build. Called
    by the embedding cache on its first lookup, never at wrap time; answers
    None when the server cannot report the digest, so the cache bypasses
    rather than keying on the model name alone. ``timeout`` is how long it
    waits in all (``settings.cache.model_build_timeout``).
    """

    async def report(base_url: str, model: str) -> Mapping[str, Any]:
        """What the Ollama server says about ``model`` (looked up at call time, so fakeable)."""
        from chaoscypher_core.adapters.llm.providers import ollama_provider

        wait = ollama_provider.MODEL_BUILD_TIMEOUT_SECONDS if timeout is None else timeout
        return await ollama_provider.ollama_model_build(
            base_url, model, timeout=wait, parameters=False, auth=auth
        )

    by_model = digest_build_resolver("ollama", base_url, report)

    async def resolve() -> str | None:
        """The embedder's build, by the shared digest resolver."""
        return await by_model(model)

    return resolve


def create_embedding_provider(settings: EngineSettings) -> EmbeddingProviderProtocol:
    """Create an embedding provider from engine settings, behind the embedding cache.

    Reads ``settings.embedding.provider`` and constructs the matching
    concrete provider with arguments drawn from the appropriate settings
    groups (embedding, search, paths, llm), then wraps it in the embedding
    cache (:func:`chaoscypher_core.cache.wiring.wrap_embedding`) unless
    ``settings.cache.embeddings.enabled`` is off.

    Args:
        settings: Full engine settings.

    Returns:
        Configured embedding provider implementing EmbeddingProviderProtocol.

    Raises:
        ValueError: If the provider name is unknown or a required API key
            is missing for a cloud provider.

    """
    provider = _build_embedding_provider(settings)
    resolve_build = (
        ollama_embedding_build(
            provider.base_url,
            provider.model_name,
            timeout=settings.cache.model_build_timeout,
            auth=provider.auth,
        )
        if isinstance(provider, OllamaEmbeddingProvider)
        else None
    )
    return wrap_embedding(provider, settings, resolve_build=resolve_build)


def vector_search_on(settings: EngineSettings | Settings) -> bool:
    """Whether these settings want vectors, for a caller that hands the embedding to a worker."""
    return settings.search.enable_vector_search


def embedding_provider_for(settings: EngineSettings) -> EmbeddingProviderProtocol | None:
    """The embedding provider these settings call for, or None when vector search is off.

    With :func:`vector_search_on`, the one reader of
    ``search.enable_vector_search`` in the code base: the
    Engine, the commit service's fallback and every other builder in the
    Engine's reach ask this function instead of reading the switch, so a
    keyword-only process never builds or calls an embedding model. None
    means keyword-only to every consumer.

    Args:
        settings: Full engine settings.

    Returns:
        The provider :func:`create_embedding_provider` builds, or None when
        ``settings.search.enable_vector_search`` is false.

    """
    if not vector_search_on(settings):
        return None
    return create_embedding_provider(settings)


def provider_inputs(settings: EngineSettings) -> tuple[object, ...]:
    """Everything the functions above read from ``settings``, the cache wrapper included.

    Two settings with equal inputs call for the same provider, so a cached one
    can be kept.
    """
    return (
        settings.embedding,
        settings.search.enable_vector_search,
        settings.search.vector_dimensions,
        (resolve_ollama_base_url(settings), ollama_keys(settings.llm))
        if settings.embedding.provider == "ollama"
        else None,
        settings.paths.data_dir,
        settings.cache.embeddings,
        settings.cache.resolved_dir(settings.paths.data_dir),
        settings.database.connection_timeout_secs,
        retry_args(settings),
    )


def require_embedding_provider(
    provider: EmbeddingProviderProtocol | None, action: str
) -> EmbeddingProviderProtocol:
    """The provider, or a :class:`VectorSearchOff` naming the action that needed it.

    Args:
        provider: A provider from :func:`embedding_provider_for` (None when
            vector search is off).
        action: What needs vectors, as the start of a sentence
            (``"Semantic search"``).

    Returns:
        ``provider`` when it is not None.

    Raises:
        VectorSearchOff: When ``provider`` is None.

    """
    if provider is None:
        raise VectorSearchOff(action)
    return provider


def _build_embedding_provider(settings: EngineSettings) -> EmbeddingProviderProtocol:
    """The concrete provider ``settings.embedding.provider`` names (unwrapped).

    Raises:
        ValueError: If the provider name is unknown or a required API key
            is missing for a cloud provider.

    """
    provider = settings.embedding.provider
    model_name = settings.embedding.model
    vector_dimensions = settings.search.vector_dimensions

    if provider == "local":
        cache_dir = Path(settings.paths.data_dir) / "models" / "embeddings"
        logger.info(
            "embedding_provider_created",
            provider=provider,
            model=model_name,
            dimensions=vector_dimensions,
        )
        return LocalEmbeddingProvider(
            model_name=model_name,
            vector_dimensions=vector_dimensions,
            cache_dir=cache_dir,
        )

    if provider == "ollama":
        base_url = resolve_ollama_base_url(settings)
        logger.info(
            "embedding_provider_created",
            provider=provider,
            model=model_name,
            dimensions=vector_dimensions,
            base_url=base_url,
        )
        return OllamaEmbeddingProvider(
            model_name=model_name,
            vector_dimensions=vector_dimensions,
            base_url=base_url,
            retry=retry_args(settings),
            auth=ollama_auth(settings.llm),
            num_ctx=settings.embedding.ollama_num_ctx,
        )

    if provider in _CLOUD_PROVIDERS:
        if not settings.embedding.api_key:
            msg = f"API key required for {provider} embedding provider"
            raise ValueError(msg)
        api_key = settings.embedding.api_key.get_secret_value()

        api_base = settings.embedding.api_base

        logger.info(
            "embedding_provider_created",
            provider=provider,
            model=model_name,
            dimensions=vector_dimensions,
        )

        if provider == "openai":
            return OpenAIEmbeddingProvider(
                model_name=model_name,
                vector_dimensions=vector_dimensions,
                api_key=api_key,
                api_base=api_base,
                retry=retry_args(settings),
            )

        return GeminiEmbeddingProvider(
            model_name=model_name,
            vector_dimensions=vector_dimensions,
            api_key=api_key,
            api_base=api_base,
            retry=retry_args(settings),
        )

    msg = f"Unknown embedding provider: {provider}"
    raise ValueError(msg)


def validate_embedding_model(
    provider_type: str, model_name: str, settings: EngineSettings
) -> ModelValidationResult:
    """Validate that a model name is valid for the given provider.

    Checks the curated model registry for known dimensions. Unknown models
    are accepted with ``native_dimensions=None`` since runtime validation
    will catch truly invalid names when the provider is actually used.

    Args:
        provider_type: Provider identifier ("local", "ollama", "openai", "gemini").
        model_name: Model name to validate.
        settings: Engine settings (reserved for future provider-specific checks).

    Returns:
        ModelValidationResult indicating validity and known dimensions.

    """
    _ = settings  # Reserved for future provider-specific validation

    native_dimensions = get_curated_dimensions(model_name)

    if native_dimensions is not None:
        return ModelValidationResult(
            valid=True,
            model=model_name,
            native_dimensions=native_dimensions,
        )

    # Not in curated registry -- accept for now, runtime will validate
    return ModelValidationResult(
        valid=True,
        model=model_name,
        native_dimensions=None,
    )


__all__ = [
    "create_embedding_provider",
    "embedding_provider_for",
    "ollama_embedding_build",
    "require_embedding_provider",
    "validate_embedding_model",
    "vector_search_on",
]
