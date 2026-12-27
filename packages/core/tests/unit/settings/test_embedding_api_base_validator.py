# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The embedding endpoints must ride the same URL-safety guard as its siblings.

Every other operator-settable custom-endpoint field
(``LexiconSettings.url``, ``OllamaInstance.base_url``,
``LLMSettings.openai_base_url``) validates through
``validate_url_safety``. ``ollama_api_base`` outranks the validated Ollama
``base_url`` in the embedding factory and the cloud ones receive the
embedding API key with every request, so left unvalidated they would be
the fields where a mis-set endpoint silently exfiltrates the key.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from chaoscypher_core.settings import EmbeddingSettings


pytestmark = pytest.mark.parametrize(
    "field", ["ollama_api_base", "openai_api_base", "gemini_api_base"]
)


def test_rejects_cloud_metadata_endpoint(field: str) -> None:
    with pytest.raises(ValidationError, match="cloud metadata address"):
        EmbeddingSettings(**{field: "http://169.254.169.254/latest/meta-data"})


def test_rejects_non_http_scheme(field: str) -> None:
    with pytest.raises(ValidationError, match="http://"):
        EmbeddingSettings(**{field: "file:///etc/passwd"})


def test_none_and_empty_pass_through_as_unset(field: str) -> None:
    """Falsy values mean "no override" to the factory and must survive round-trips."""
    assert getattr(EmbeddingSettings(**{field: None}), field) is None
    assert getattr(EmbeddingSettings(**{field: ""}), field) == ""


def test_local_and_lan_http_urls_stay_allowed(field: str) -> None:
    """Permissive policy — local Ollama / LAN endpoints keep working."""
    for url in (
        "http://localhost:11434",
        "http://127.0.0.1:11434",
        "http://192.168.1.100:8080",
        "https://api.openai.com",
    ):
        assert getattr(EmbeddingSettings(**{field: url}), field) == url
