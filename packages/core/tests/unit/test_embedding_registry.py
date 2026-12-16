# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Coverage for the curated embedding model registry.

Exercises ``get_default_model``, ``resolve_model_name`` (local / ollama /
openai / gemini, plus the None misses), and ``get_curated_dimensions`` across
curated, cloud, and display-name identifiers.
"""

from __future__ import annotations

from chaoscypher_core.embedding_registry import (
    get_curated_dimensions,
    get_default_model,
    resolve_model_name,
)


# ---------------------------------------------------------------------------
# get_default_model
# ---------------------------------------------------------------------------


def test_get_default_model_returns_flagged_default() -> None:
    """The default model is the curated entry flagged default=True."""
    model = get_default_model()
    assert model.default is True
    assert model.name == "Qwen3 Embedding 4B"
    assert model.local == "Qwen/Qwen3-Embedding-4B"


# ---------------------------------------------------------------------------
# resolve_model_name
# ---------------------------------------------------------------------------


def test_resolve_local_by_display_name() -> None:
    """A curated display name resolves to the local HF id for provider 'local'."""
    assert resolve_model_name("Qwen3 Embedding 0.6B", "local") == "Qwen/Qwen3-Embedding-0.6B"


def test_resolve_local_by_ollama_tag_returns_local_id() -> None:
    """Matching on the ollama tag still returns the local id for provider 'local'."""
    assert resolve_model_name("qwen3-embedding:0.6b", "local") == "Qwen/Qwen3-Embedding-0.6B"


def test_resolve_ollama_returns_ollama_tag() -> None:
    """For provider 'ollama' the ollama tag is returned."""
    assert resolve_model_name("Qwen3 Embedding 0.6B", "ollama") == "qwen3-embedding:0.6b"


def test_resolve_curated_miss_returns_none() -> None:
    """An unknown curated identifier resolves to None."""
    assert resolve_model_name("does-not-exist", "local") is None


def test_resolve_openai_by_model_id() -> None:
    """OpenAI cloud models resolve by their model id."""
    assert resolve_model_name("text-embedding-3-large", "openai") == "text-embedding-3-large"


def test_resolve_gemini_by_display_name() -> None:
    """Gemini cloud models resolve by display name to their model id."""
    assert resolve_model_name("Gemini Embedding 001", "gemini") == "gemini-embedding-001"


def test_resolve_cloud_miss_returns_none() -> None:
    """An unknown cloud identifier resolves to None."""
    assert resolve_model_name("nonexistent-cloud-model", "openai") is None


def test_resolve_unknown_provider_returns_none() -> None:
    """A provider with no curated/cloud entries yields None."""
    assert resolve_model_name("anything", "huggingface") is None


# ---------------------------------------------------------------------------
# get_curated_dimensions
# ---------------------------------------------------------------------------


def test_dimensions_curated_by_local_id() -> None:
    """Dimensions are found by a curated local id."""
    assert get_curated_dimensions("Qwen/Qwen3-Embedding-4B") == 2560


def test_dimensions_curated_by_ollama_tag() -> None:
    """Dimensions are found by a curated ollama tag."""
    assert get_curated_dimensions("bge-m3") == 1024


def test_dimensions_cloud_by_model_id() -> None:
    """Dimensions are found by a cloud model id."""
    assert get_curated_dimensions("text-embedding-3-small") == 1536


def test_dimensions_by_display_name() -> None:
    """Dimensions are found by a display name (cloud)."""
    assert get_curated_dimensions("Gemini Embedding 2 Preview") == 3072


def test_dimensions_unknown_returns_none() -> None:
    """An unknown identifier yields None dimensions."""
    assert get_curated_dimensions("mystery-model") is None


# ---------------------------------------------------------------------------
# canonical_embedding_model (gap 10, 2026-10-20)
# ---------------------------------------------------------------------------


def test_the_cpu_and_ollama_names_of_one_curated_model_are_one_canonical_name() -> None:
    """The "same model?" check compared names, so moving the embeddings from the CPU model to
    its Ollama twin forced a full re-embed of an unchanged space.
    """
    from chaoscypher_core.embedding_registry import canonical_embedding_model

    local = canonical_embedding_model("Qwen/Qwen3-Embedding-0.6B")
    assert canonical_embedding_model("qwen3-embedding:0.6b") == local
    assert canonical_embedding_model("Qwen3 Embedding 0.6B") == local
    assert canonical_embedding_model("Qwen/Qwen3-Embedding-4B") != local
    assert canonical_embedding_model("some-other-model") == "some-other-model"
    assert canonical_embedding_model("") == ""


def test_same_embedding_model_is_one_rule_for_every_spelling() -> None:
    """The shared predicate: curated spellings agree, distinct models do not."""
    from chaoscypher_core.embedding_registry import same_embedding_model

    assert same_embedding_model("Qwen/Qwen3-Embedding-0.6B", "qwen3-embedding:0.6b")
    assert same_embedding_model("Qwen3 Embedding 0.6B", "Qwen/Qwen3-Embedding-0.6B")
    assert not same_embedding_model("qwen3-embedding:0.6b", "qwen3-embedding:4b")
    assert same_embedding_model("custom-model", "custom-model")
    assert not same_embedding_model("custom-model", "other-model")


def test_an_ollama_tag_spelled_with_latest_names_the_same_curated_model() -> None:
    """Ollama reports ``bge-m3`` as ``bge-m3:latest``; every lookup read that spelling as an
    unknown model (no dimensions, no canonical name, so a re-embed of an unchanged space).
    """
    from chaoscypher_core.embedding_registry import (
        CURATED_EMBEDDING_MODELS,
        canonical_embedding_model,
    )

    untagged = [m for m in CURATED_EMBEDDING_MODELS if ":" not in m.ollama]
    assert untagged, "the registry no longer has an untagged Ollama name to exercise"
    for model in untagged:
        spelled = f"{model.ollama}:latest"
        assert canonical_embedding_model(spelled) == model.local
        assert get_curated_dimensions(spelled) == model.dimensions
        assert resolve_model_name(spelled, "local") == model.local
        assert resolve_model_name(spelled, "ollama") == model.ollama
    # A different tag of the same family is a different model.
    assert canonical_embedding_model("bge-m3:567m") == "bge-m3:567m"
    assert canonical_embedding_model("qwen3-embedding") == "qwen3-embedding"
