# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The embedding models the setup wizard starts from come from their one source each."""

from __future__ import annotations

import pytest

from chaoscypher_core.embedding_registry import get_default_model
from chaoscypher_core.settings import EmbeddingSettings, SearchSettings
from chaoscypher_cortex.features.settings.api import get_embedding_models


@pytest.mark.asyncio
async def test_the_defaults_are_the_registrys_for_ollama_and_the_settings_for_local() -> None:
    defaults = (await get_embedding_models("alice")).defaults

    registry_default = get_default_model()
    assert defaults["ollama"].model == registry_default.ollama
    assert defaults["ollama"].dimensions == registry_default.dimensions

    # An untouched install and the wizard's local choice are one model, and the
    # vector index an untouched install creates fits it.
    assert defaults["local"].model == EmbeddingSettings().model
    assert defaults["local"].dimensions == SearchSettings().vector_dimensions
