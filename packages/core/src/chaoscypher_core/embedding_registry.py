# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Curated embedding model registry.

Defines vetted embedding models with known characteristics for local (CPU),
Ollama, and cloud providers. The registry enables model resolution by
display name or provider-specific ID, and provides dimension lookups
for automatic vector index configuration.

Pure data with no provider dependency, so it sits outside ``adapters``:
Core services (the package importer) and adapters (the search repository)
share :func:`same_embedding_model` from here without a port-compliance
exception (import-linter CC012).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.utils.ollama_model_tags import normalize_ollama_tag


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings


class CuratedModel(BaseModel):
    """A curated local embedding model with known characteristics.

    Represents a vetted embedding model available through Ollama with
    pre-defined dimensions and Matryoshka Representation Learning (MRL) support.

    Attributes:
        name: Human-readable model name.
        local: Local model identifier (e.g., "nomic-embed-text").
        ollama: Ollama-specific model tag (e.g., "nomic-embed-text:latest").
        dimensions: Native embedding dimensions.
        mrl: Whether the model supports Matryoshka Representation Learning.
        default: Whether this is the default model.

    """

    name: str = Field(description="Human-readable model name")
    local: str = Field(description="Local model identifier")
    ollama: str = Field(description="Ollama-specific model tag")
    dimensions: int = Field(description="Native embedding dimensions")
    mrl: bool = Field(description="Whether the model supports Matryoshka Representation Learning")
    default: bool = Field(default=False, description="Whether this is the default model")

    model_config = ConfigDict(extra="forbid")


class CloudModel(BaseModel):
    """A cloud embedding model definition.

    Represents an embedding model available through a cloud provider
    (e.g., OpenAI, Gemini) with known dimensions and capabilities.

    Attributes:
        name: Human-readable model name.
        model: Provider-specific model identifier.
        dimensions: Native embedding dimensions.
        mrl: Whether the model supports Matryoshka Representation Learning.
        current: Whether this model is currently available from the provider.

    """

    name: str = Field(description="Human-readable model name")
    model: str = Field(description="Provider-specific model identifier")
    dimensions: int = Field(description="Native embedding dimensions")
    mrl: bool = Field(description="Whether the model supports Matryoshka Representation Learning")
    current: bool = Field(default=True, description="Whether this model is currently available")

    model_config = ConfigDict(extra="forbid")


# ============================================================================
# Curated Local / Ollama Models
# ============================================================================

CURATED_EMBEDDING_MODELS: list[CuratedModel] = [
    CuratedModel(
        name="Qwen3 Embedding 0.6B",
        local="Qwen/Qwen3-Embedding-0.6B",
        ollama="qwen3-embedding:0.6b",
        dimensions=1024,
        mrl=True,
    ),
    CuratedModel(
        name="Qwen3 Embedding 4B",
        local="Qwen/Qwen3-Embedding-4B",
        ollama="qwen3-embedding:4b",
        dimensions=2560,
        mrl=True,
        default=True,
    ),
    CuratedModel(
        name="Qwen3 Embedding 8B",
        local="Qwen/Qwen3-Embedding-8B",
        ollama="qwen3-embedding:8b",
        dimensions=4096,
        mrl=True,
    ),
    CuratedModel(
        name="BGE-M3",
        local="BAAI/bge-m3",
        ollama="bge-m3",
        dimensions=1024,
        # BGE-M3 doesn't ship MRL: dimension is fixed at 1024.
        mrl=False,
    ),
    CuratedModel(
        name="EmbeddingGemma 300M",
        local="google/embeddinggemma-300m",
        ollama="embeddinggemma",
        dimensions=768,
        mrl=True,
    ),
]

# ============================================================================
# Cloud Provider Models
# ============================================================================

CLOUD_EMBEDDING_MODELS: dict[str, list[CloudModel]] = {
    "openai": [
        CloudModel(
            name="Text Embedding 3 Large",
            model="text-embedding-3-large",
            dimensions=3072,
            mrl=True,
            current=True,
        ),
        CloudModel(
            name="Text Embedding 3 Small",
            model="text-embedding-3-small",
            dimensions=1536,
            mrl=True,
            current=False,
        ),
    ],
    "gemini": [
        CloudModel(
            # Multimodal (text + image + audio + video). Native 3072d, MRL-truncatable
            # to 768 / 1536 / 3072. Released Nov 2025 as the successor to
            # `gemini-embedding-001` for callers that want a single embedding space
            # across modalities.
            name="Gemini Embedding 2 Preview",
            model="gemini-embedding-2-preview",
            dimensions=3072,
            mrl=True,
            current=True,
        ),
        CloudModel(
            # Text-only flagship, generally available. Default 3072d with MRL.
            name="Gemini Embedding 001",
            model="gemini-embedding-001",
            dimensions=3072,
            mrl=True,
            current=False,
        ),
    ],
}


# ============================================================================
# Helper Functions
# ============================================================================


def get_default_model() -> CuratedModel:
    """Return the default curated embedding model.

    Returns:
        The CuratedModel instance marked as default.

    Raises:
        ValueError: If no default model is defined in the registry.

    """
    for model in CURATED_EMBEDDING_MODELS:
        if model.default:
            return model
    msg = "No default embedding model defined in CURATED_EMBEDDING_MODELS"
    raise ValueError(msg)


def get_local_default_model() -> CuratedModel:
    """Return the curated model an untouched install embeds with, on the CPU.

    Named by ``EmbeddingSettings.model``: lighter than :func:`get_default_model`,
    which assumes a GPU.

    Raises:
        ValueError: If the settings default is not in the registry.

    """
    from chaoscypher_core.settings import EmbeddingSettings

    name = EmbeddingSettings.model_fields["model"].default
    model = _find_curated(name)
    if model is None:
        msg = f"The default embedding model {name} is not in CURATED_EMBEDDING_MODELS"
        raise ValueError(msg)
    return model


def _find_curated(identifier: str) -> CuratedModel | None:
    """The curated entry an identifier names, or None.

    The one matcher every lookup below uses. An Ollama tag is compared
    tag-normalized, so ``bge-m3`` and ``bge-m3:latest`` (the spelling
    Ollama's ``/api/tags`` reports and its model pickers store) are one model.
    """
    ollama_tag = normalize_ollama_tag(identifier)
    for model in CURATED_EMBEDDING_MODELS:
        if identifier in (model.name, model.local):
            return model
        if ollama_tag == normalize_ollama_tag(model.ollama):
            return model
    return None


def resolve_model_name(display_or_id: str, provider: str) -> str | None:
    """Resolve a display name or model ID to the provider-specific model name.

    Searches curated models (for local/ollama providers) and cloud models
    (for openai/gemini providers) by display name, local ID, ollama tag,
    or cloud model ID.

    Args:
        display_or_id: Human-readable name or provider-specific model identifier.
        provider: Target provider ("local", "ollama", "openai", "gemini").

    Returns:
        Provider-specific model name string, or None if not found in the registry.

    """
    # Search curated models for local/ollama providers
    if provider in ("local", "ollama"):
        model = _find_curated(display_or_id)
        if model is None:
            return None
        return model.local if provider == "local" else model.ollama

    # Search cloud models for cloud providers
    cloud_models = CLOUD_EMBEDDING_MODELS.get(provider, [])
    for cloud_model in cloud_models:
        if display_or_id in (cloud_model.name, cloud_model.model):
            return cloud_model.model
    return None


def canonical_embedding_model(model_id: str) -> str:
    """One name for one curated model, whatever spelling names it.

    The local id, the Ollama tag and the display name of a curated entry all
    map to its local id; a name the registry does not know is returned as is.
    The search repository and the package importer compare models through this
    (via :func:`same_embedding_model`),
    so moving the embeddings between the CPU model and its Ollama twin is not
    a model change (2026-10-20: a string compare forced a full re-embed).
    """
    model = _find_curated(model_id)
    return model.local if model is not None else model_id


def same_embedding_model(a: str, b: str) -> bool:
    """Whether two model ids name one embedding space.

    The single "same embedding model?" rule: both ids go through
    :func:`canonical_embedding_model`, so a curated model's CPU id, Ollama
    tag and display name all agree. Every place that decides whether stored
    vectors are still valid (the search index's model-change check, the
    package importer's bundled-embedding restore) asks this, never ``==``.
    """
    return canonical_embedding_model(a) == canonical_embedding_model(b)


def get_curated_dimensions(model_id: str) -> int | None:
    """Look up the native embedding dimensions for a model by any identifier.

    Searches both curated and cloud model registries by local ID, ollama tag,
    cloud model ID, or display name.

    Args:
        model_id: Model identifier (local, ollama, cloud, or display name).

    Returns:
        Native embedding dimensions, or None if the model is not in the registry.

    """
    # Search curated models
    curated = _find_curated(model_id)
    if curated is not None:
        return curated.dimensions

    # Search cloud models
    for cloud_models in CLOUD_EMBEDDING_MODELS.values():
        for cloud_model in cloud_models:
            if model_id in (cloud_model.name, cloud_model.model):
                return cloud_model.dimensions

    return None


def refuse_too_many_dimensions(current: Settings, new: Settings) -> None:
    """Refuse a settings change that stores more dimensions than the embedding model gives.

    The provider refuses such a vector, so every embed would fail while the health
    checks, which never look at dimensions, stay green. Checked only when the change
    moves either side, so an install that is already wrong can still save its other
    settings; a model outside the registry has no known size and passes.

    Raises:
        ValidationError: When ``search.vector_dimensions`` is above the registry size
            of ``embedding.model``.
    """
    model, wanted = new.embedding.model, new.search.vector_dimensions
    if (current.embedding.model, current.search.vector_dimensions) == (model, wanted):
        return
    native = get_curated_dimensions(model)
    if native is None or wanted <= native:
        return
    msg = (
        f"search.vector_dimensions is {wanted}, but the embedding model {model} gives only "
        f"{native}: every embed would fail. Set search.vector_dimensions to {native} or less "
        "first, or in the same change."
    )
    raise ValidationError(msg, field="search.vector_dimensions")


__all__ = [
    "CLOUD_EMBEDDING_MODELS",
    "CURATED_EMBEDDING_MODELS",
    "CloudModel",
    "CuratedModel",
    "canonical_embedding_model",
    "get_curated_dimensions",
    "get_default_model",
    "get_local_default_model",
    "refuse_too_many_dimensions",
    "resolve_model_name",
    "same_embedding_model",
]
