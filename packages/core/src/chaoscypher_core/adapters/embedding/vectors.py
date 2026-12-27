# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Vector shaping shared by every embedding provider and the vector index.

Two rules, one place:

- **Unit length.** Every vector the vector index stores or is queried with is
  scaled to unit L2 norm (:func:`normalize_vector`), so the index's ranking
  (cosine) and any L2 ranking agree, and a similarity is a plain dot product.
- **MRL truncation is explicit.** A Matryoshka model's vector may be cut to
  fewer dimensions than it was trained with (``search.vector_dimensions``),
  but a cut vector is no longer unit length: :func:`fit_dimensions` cuts *and*
  re-normalises, and refuses to pad a vector that is shorter than asked. Until
  2026-10-06 the Ollama provider cut qwen3-embedding:4b's 2560 dimensions to
  1024 silently and stored the stub un-normalised, while the benchmark's naive
  rung embedded the same text at 2560 (audit R1/R7).

Every provider returns its vectors through :func:`fit_provider_vector` (the
OpenAI and Gemini providers passed the API's vectors through as returned
until the wave-2 audit; a guard test runs every provider the factory builds).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import structlog

from chaoscypher_core.exceptions import LLMError


logger = structlog.get_logger(__name__)


def _l2_norm(vector: Sequence[float]) -> float:
    """The L2 norm; NaN or infinite when a value is, or when the values are that large."""
    return math.sqrt(math.fsum(float(v) * float(v) for v in vector))


def normalize_vector(vector: Sequence[float]) -> list[float]:
    """``vector`` scaled to unit L2 norm (a zero vector is returned unchanged).

    Args:
        vector: Any embedding vector.

    Returns:
        A new list of floats whose L2 norm is 1.0 (or all zeros).
    """
    norm = _l2_norm(vector)
    if norm == 0.0:
        return [float(v) for v in vector]
    return [float(v) / norm for v in vector]


def fit_dimensions(vector: Sequence[float], dimensions: int) -> list[float]:
    """``vector`` cut to its first ``dimensions`` values (MRL) and re-normalised to unit length.

    Args:
        vector: A model's raw embedding.
        dimensions: The dimensions wanted; at most ``len(vector)``.

    Returns:
        The unit-length vector of exactly ``dimensions`` values.

    Raises:
        ValueError: When the model's vector is shorter than ``dimensions``
            (padding would invent values the index then ranks on), or when its
            norm is not finite (a NaN would be stored, and match nothing).
    """
    if dimensions < 1:
        msg = f"dimensions must be at least 1, got {dimensions}"
        raise ValueError(msg)
    if len(vector) < dimensions:
        msg = (
            f"the embedding model returned {len(vector)} dimensions, fewer than the "
            f"{dimensions} configured (search.vector_dimensions); set it to the model's "
            f"native size or below"
        )
        raise ValueError(msg)
    cut = vector[:dimensions]
    if not math.isfinite(_l2_norm(cut)):
        msg = "the embedding model returned a vector with NaN, infinite or overflowing values"
        raise ValueError(msg)
    return normalize_vector(cut)


def fit_provider_vector(
    vector: Sequence[float], dimensions: int, *, provider: str, model: str
) -> list[float]:
    """A provider's raw vector at ``dimensions`` and unit length (:func:`fit_dimensions`).

    The one exit every embedding provider's vectors take.

    Args:
        vector: The model's raw embedding.
        dimensions: The provider's ``vector_dimensions``.
        provider: The provider type, for the error.
        model: The model name, for the error.

    Returns:
        The unit-length vector of exactly ``dimensions`` values.

    Raises:
        LLMError: When the model returned fewer dimensions than configured, or
            values that are no finite numbers.
    """
    if len(vector) > dimensions and (provider, model) not in _TRUNCATION_LOGGED:
        # Once per model: ``search.vector_dimensions`` promises the provider logs the
        # cut, and only Ollama's did until the 2026-10-19 audit.
        _TRUNCATION_LOGGED.add((provider, model))
        logger.warning(
            "embedding_mrl_truncation",
            provider=provider,
            model=model,
            native_dimensions=len(vector),
            vector_dimensions=dimensions,
        )
    try:
        return fit_dimensions([float(v) for v in vector], dimensions)
    except ValueError as exc:
        msg = f"{provider} embedding model {model!r}: {exc}"
        raise LLMError(msg) from exc


_TRUNCATION_LOGGED: set[tuple[str, str]] = set()
"""``(provider, model)`` pairs whose MRL cut has been logged this process."""


def check_vector_count(returned: int, sent: int, *, provider: str) -> None:
    """Refuse an answer with another number of vectors than texts sent.

    Vectors are matched to their texts by position, so a short answer would
    give every later text of the batch its neighbour's vector.

    Raises:
        LLMError: When the numbers differ.
    """
    if returned != sent:
        msg = f"{provider} returned {returned} embeddings for {sent} texts"
        raise LLMError(msg)


__all__ = ["check_vector_count", "fit_dimensions", "fit_provider_vector", "normalize_vector"]
