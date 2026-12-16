# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Embedding provider models for chaoscypher-engine.

Pydantic models for embedding provider model validation used by the
embedding abstraction layer. The curated/cloud model definitions live in
``chaoscypher_core.embedding_registry`` (port-neutral, so services can
ask "is this the same model?" without importing an adapter).

Note: ``EmbeddingHealthStatus`` used to be defined here and shimmed from
``chaoscypher_core.ports.embedding``.  It now lives only at the port,
matching the hex-arch direction (adapters depend on ports, not the other
way around).  Callers should import it from ``chaoscypher_core.ports.embedding``
or the ``chaoscypher_core.adapters.embedding`` barrel.
"""

from pydantic import BaseModel, ConfigDict, Field


__all__ = [
    "ModelValidationResult",
]


class ModelValidationResult(BaseModel):
    """Result of validating an embedding model with a provider.

    Used to verify that a model is available and report its native dimensions.

    Attributes:
        valid: Whether the model is valid and available.
        model: Model name that was validated.
        native_dimensions: Native output dimensions of the model, if known.
        error: Error message if validation failed.

    """

    valid: bool = Field(description="Whether the model is valid and available")
    model: str = Field(description="Model name that was validated")
    native_dimensions: int | None = Field(
        default=None, description="Native output dimensions of the model"
    )
    error: str | None = Field(default=None, description="Error message if validation failed")

    model_config = ConfigDict(extra="forbid")
