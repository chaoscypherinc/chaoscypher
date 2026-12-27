# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""SecretStr redaction + disk round-trip for lexicon credentials.

These tests pin the dual invariant that motivated the migration:
1. ``repr()`` and ``str()`` of the settings/config object must NOT
   contain the plaintext token (logs / error messages / structlog
   events serialize via repr).
2. ``model_dump()`` MUST emit the plaintext token, because the
   settings.yaml round-trip writes via model_dump and
   reads via model_validate. Breaking this round-trip drops the user
   out of session on the next restart.
"""

import pytest
from pydantic import SecretStr, ValidationError

from chaoscypher_core.app_config import Settings
from chaoscypher_core.services.lexicon.client import AuthConfig
from chaoscypher_core.services.lexicon.models import LexiconAuthConfig
from chaoscypher_core.settings import LexiconSettings


def test_lexicon_settings_refresh_token_redacted_in_repr():
    s = LexiconSettings(refresh_token="rt_super_secret_value")
    assert "rt_super_secret_value" not in repr(s)
    assert "rt_super_secret_value" not in str(s)


def test_lexicon_settings_token_redacted_in_repr():
    s = LexiconSettings(token="tk_access_secret_value")
    assert "tk_access_secret_value" not in repr(s)
    assert "tk_access_secret_value" not in str(s)


def test_lexicon_settings_dump_preserves_plaintext_for_disk():
    s = LexiconSettings(token="tk_v", refresh_token="rt_v")
    dumped = s.model_dump()
    assert dumped["token"] == "tk_v"
    assert dumped["refresh_token"] == "rt_v"


def test_lexicon_settings_roundtrip_through_model_dump():
    original = LexiconSettings(token="tk_v", refresh_token="rt_v")
    revived = LexiconSettings.model_validate(original.model_dump())
    assert revived.token is not None
    assert revived.refresh_token is not None
    assert revived.token.get_secret_value() == "tk_v"
    assert revived.refresh_token.get_secret_value() == "rt_v"


def test_lexicon_settings_field_type_is_secret_str():
    s = LexiconSettings(token="tk_v")
    assert isinstance(s.token, SecretStr)
    assert s.token.get_secret_value() == "tk_v"


def test_lexicon_auth_config_refresh_token_redacted_in_repr():
    c = LexiconAuthConfig(refresh_token="rt_super_secret_value")
    assert "rt_super_secret_value" not in repr(c)


def test_lexicon_auth_config_token_redacted_in_repr():
    c = LexiconAuthConfig(token="tk_secret_value")
    assert "tk_secret_value" not in repr(c)


def test_lexicon_auth_config_dump_preserves_plaintext_for_disk():
    c = LexiconAuthConfig(token="tk_v", refresh_token="rt_v")
    dumped = c.model_dump()
    assert dumped["token"] == "tk_v"
    assert dumped["refresh_token"] == "rt_v"


def test_lexicon_auth_config_roundtrip():
    original = LexiconAuthConfig(token="tk_v", refresh_token="rt_v")
    revived = LexiconAuthConfig.model_validate(original.model_dump())
    assert revived.token is not None
    assert revived.refresh_token is not None
    assert revived.token.get_secret_value() == "tk_v"
    assert revived.refresh_token.get_secret_value() == "rt_v"


@pytest.mark.parametrize("model", [LexiconSettings, lambda **kw: Settings(lexicon=kw)])
def test_a_refused_token_is_not_quoted_by_the_error(model):
    """An unquoted digits-only token in settings.yaml is a number: refused, and logged."""
    with pytest.raises(ValidationError) as exc:
        model(token=8675309867)
    assert "token" in str(exc.value)
    assert "8675309867" not in str(exc.value)


def test_client_auth_config_hides_tokens_in_repr():
    c = AuthConfig(token="tk_secret_value", refresh_token="rt_secret_value", username="alice")
    assert "secret_value" not in repr(c)
    assert "alice" in repr(c)
