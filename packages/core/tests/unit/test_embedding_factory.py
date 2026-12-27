# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for LocalEmbeddingProvider.from_settings() and create_embedding_provider()."""

import pytest

from chaoscypher_core.adapters.embedding import create_embedding_provider
from chaoscypher_core.adapters.embedding.factory import provider_inputs
from chaoscypher_core.adapters.embedding.local_provider import LocalEmbeddingProvider
from chaoscypher_core.cache.embedding import CachedEmbeddingProvider
from chaoscypher_core.repo_factories import embedding_factory
from chaoscypher_core.settings import EngineSettings


@pytest.mark.unit
@pytest.mark.core
class TestEmbeddingServiceFactory:
    """Tests for from_settings class method and factory function."""

    def test_from_settings_creates_service(self):
        """from_settings() should create a properly configured service."""
        settings = EngineSettings()
        service = LocalEmbeddingProvider.from_settings(settings)
        assert isinstance(service, LocalEmbeddingProvider)
        assert service.model_name == settings.embedding.model
        assert service.vector_dimensions == settings.search.vector_dimensions

    def test_from_settings_uses_custom_model(self):
        """from_settings() should respect custom embedding settings."""
        settings = EngineSettings(
            embedding={"model": "custom/model"},
            search={"vector_dimensions": 512},
        )
        service = LocalEmbeddingProvider.from_settings(settings)
        assert service.model_name == "custom/model"
        assert service.vector_dimensions == 512

    def test_create_embedding_provider_returns_local_by_default(self):
        """create_embedding_provider() should return LocalEmbeddingProvider with default settings."""
        settings = EngineSettings()
        provider = create_embedding_provider(settings)
        assert isinstance(provider, CachedEmbeddingProvider)  # the cache is on by default
        assert isinstance(provider.inner, LocalEmbeddingProvider)
        assert provider.model_name == settings.embedding.model


def _set(path: str, value: object) -> EngineSettings:
    """Default settings with one value changed."""
    settings = EngineSettings()
    *groups, field = path.split(".")
    target: object = settings
    for group in groups:
        target = getattr(target, group)
    setattr(target, field, value)
    return settings


@pytest.mark.parametrize(
    ("path", "value", "kept"),
    [
        ("embedding.model", "other", False),
        ("search.vector_dimensions", 64, False),
        ("paths.data_dir", "elsewhere", False),
        ("search.enable_vector_search", False, False),
        ("cache.embeddings.enabled", False, False),
        ("cache.dir", "elsewhere", False),
        ("cache.completions.enabled", False, True),
        ("retries.embedding_max_retries", 9, False),
        ("graphrag.include_unevidenced_edges", None, True),
        ("search.max_search_results", 7, True),
    ],
)
def test_only_a_change_the_embedder_reads_clears_it(
    monkeypatch: pytest.MonkeyPatch, path: str, value: object, kept: bool
) -> None:
    """A worker reloads on every settings save; dropping a loaded local model each time costs 1 GB of loading."""
    embedder = object()
    monkeypatch.setattr(embedding_factory, "_embedding_service", embedder)
    monkeypatch.setattr(embedding_factory, "_built_from", provider_inputs(EngineSettings()))
    if value is None:
        value = not EngineSettings().graphrag.include_unevidenced_edges
    embedding_factory.refresh_embedding_service(_set(path, value))
    assert (embedding_factory._embedding_service is embedder) is kept
