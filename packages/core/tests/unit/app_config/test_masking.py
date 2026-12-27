# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the settings masking helpers.

Covers the boolean-style mask_secret_value (returns "configured" / None)
and the allow-list-aware mask_settings_dict.
"""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import BaseModel, SecretStr

from chaoscypher_core.app_config import (
    _SECRET_FIELD_PATHS,
    _SECRET_MAPPING_PATHS,
    Settings,
    is_secret_path,
    mask_secret_value,
    mask_settings_dict,
)


# ---------------------------------------------------------------------------
# mask_secret_value
# ---------------------------------------------------------------------------


class TestMaskSecretValueSecurity:
    """Ensure no secret content is ever leaked through the masked value."""

    def test_long_string_returns_configured(self) -> None:
        masked = mask_secret_value("sk-abcdefghijklmnopqrstuvwx")
        assert masked == "configured"

    def test_long_string_does_not_leak_prefix(self) -> None:
        masked = mask_secret_value("sk-abcdefghijklmnopqrstuvwx")
        assert "sk-a" not in str(masked)

    def test_long_string_does_not_leak_suffix(self) -> None:
        masked = mask_secret_value("sk-abcdefghijklmnopqrstuvwx")
        assert "uvwx" not in str(masked)

    def test_short_string_returns_configured(self) -> None:
        # Previously returned "****configured****"; must still not leak value
        masked = mask_secret_value("short")
        assert masked == "configured"
        assert "short" not in str(masked)


class TestMaskSecretValueUnset:
    def test_none_returns_none(self) -> None:
        assert mask_secret_value(None) is None

    def test_empty_string_returns_none(self) -> None:
        assert mask_secret_value("") is None


class TestMaskSecretValueSecretStr:
    """Accepts SecretStr.

    Pydantic v2 model_dump returns SecretStr unwrapped only when mode='json';
    dict mode returns SecretStr objects.
    """

    def test_secretstr_long_returns_configured(self) -> None:
        assert mask_secret_value(SecretStr("sk-12345678901234567890")) == "configured"

    def test_secretstr_short_returns_configured(self) -> None:
        assert mask_secret_value(SecretStr("short")) == "configured"

    def test_secretstr_empty_returns_none(self) -> None:
        assert mask_secret_value(SecretStr("")) is None


# ---------------------------------------------------------------------------
# mask_settings_dict — allow-list parameter
# ---------------------------------------------------------------------------


class TestMaskSettingsDictAllowList:
    def test_custom_secret_key_masked(self) -> None:
        """Future secret keys not on the default list are masked when enrolled."""
        raw = {"plugins": {"my_plugin": {"credential": "supersecret"}}}
        masked = mask_settings_dict(
            raw,
            secret_keys=("api_key", "password", "credential", "token"),
        )
        assert masked["plugins"]["my_plugin"]["credential"] != "supersecret"
        assert masked["plugins"]["my_plugin"]["credential"] == "configured"

    def test_default_api_key_masked(self) -> None:
        raw = {"llm": {"openai_api_key": "sk-supersecret"}}
        masked = mask_settings_dict(raw)
        # openai_api_key contains "api_key" substring → should be masked
        assert masked["llm"]["openai_api_key"] == "configured"

    def test_non_secret_key_not_masked(self) -> None:
        raw = {"llm": {"model": "gpt-4"}}
        masked = mask_settings_dict(raw)
        assert masked["llm"]["model"] == "gpt-4"

    def test_nested_password_masked(self) -> None:
        raw = {"db": {"password": "hunter2", "host": "localhost"}}
        masked = mask_settings_dict(raw)
        assert masked["db"]["password"] == "configured"
        assert masked["db"]["host"] == "localhost"

    def test_allow_list_none_not_masked(self) -> None:
        """Keys not in the allow-list are not masked even if they look secret-ish."""
        raw = {"db": {"credential": "supersecret"}}
        # "credential" is NOT in the default allow-list
        masked = mask_settings_dict(raw)
        assert masked["db"]["credential"] == "supersecret"


class TestMaskSettingsDictTypeAware:
    """Keyword-based masking must only touch string-like values.

    Many production fields contain a secret keyword as a substring while
    holding numeric or boolean values (token-count caps, rate-limit
    counters, cost-tracking flags). Masking those would clobber the value
    with the literal string "configured", breaking PATCH /settings round
    trips with pydantic int/float/bool parsing errors.
    """

    def test_int_field_with_token_substring_not_masked(self) -> None:
        raw = {"llm": {"openai_max_output_tokens": 8192}}
        masked = mask_settings_dict(raw)
        assert masked["llm"]["openai_max_output_tokens"] == 8192

    def test_float_field_with_token_substring_not_masked(self) -> None:
        raw = {"llm": {"token_cost_input_per_million": 1.5}}
        masked = mask_settings_dict(raw)
        assert masked["llm"]["token_cost_input_per_million"] == 1.5

    def test_bool_field_with_token_substring_not_masked(self) -> None:
        raw = {"llm": {"enable_token_cost_tracking": True}}
        masked = mask_settings_dict(raw)
        assert masked["llm"]["enable_token_cost_tracking"] is True

    def test_int_field_with_api_key_substring_not_masked(self) -> None:
        # rate_limit.api_key_max_requests / api_key_window_seconds are int
        # counters keyed by API key, not secrets themselves.
        raw = {"rate_limit": {"api_key_max_requests": 100, "api_key_window_seconds": 60}}
        masked = mask_settings_dict(raw)
        assert masked["rate_limit"]["api_key_max_requests"] == 100
        assert masked["rate_limit"]["api_key_window_seconds"] == 60

    def test_string_secret_still_masked_when_keyword_match(self) -> None:
        raw = {"plugins": {"x": {"my_token": "ghp_supersecret"}}}
        masked = mask_settings_dict(raw)
        assert masked["plugins"]["x"]["my_token"] == "configured"

    def test_path_field_containing_secret_keyword_not_masked(self) -> None:
        """Filesystem-path fields whose names contain a secret keyword stay readable.

        ``local_auth.session_secret_path`` / ``local_auth.edge_auth_token_path``
        are paths TO secret files, not secrets themselves. Masking them broke
        ``config show`` (rendered "configured" instead of the path) and let a
        full-object PATCH echoing the mask write the literal string
        "configured" into the path field.
        """
        raw = {
            "local_auth": {
                "session_secret_path": "/data/secrets/session_secret",
                "edge_auth_token_path": "/data/secrets/edge_auth_token",
            }
        }
        masked = mask_settings_dict(raw)
        assert masked["local_auth"]["session_secret_path"] == "/data/secrets/session_secret"
        assert masked["local_auth"]["edge_auth_token_path"] == "/data/secrets/edge_auth_token"

    def test_dir_and_filename_fields_with_secret_keyword_not_masked(self) -> None:
        raw = {
            "plugins": {
                "token_dir": "/data/tokens",
                "secret_filename": "secret.key",
            }
        }
        masked = mask_settings_dict(raw)
        assert masked["plugins"]["token_dir"] == "/data/tokens"
        assert masked["plugins"]["secret_filename"] == "secret.key"

    def test_edge_auth_token_itself_still_masked(self) -> None:
        """The actual secret (path-based mask list) keeps being masked."""
        raw = {"local_auth": {"edge_auth_token": "real-shared-token"}}
        masked = mask_settings_dict(raw)
        assert masked["local_auth"]["edge_auth_token"] == "configured"

    def test_full_settings_dict_round_trips_after_masking(self) -> None:
        """End-to-end: mask a realistic settings shape, ensure non-secret fields are unchanged."""
        raw: dict[str, object] = {
            "llm": {
                "openai_api_key": "sk-realsecret",
                "openai_max_output_tokens": 4096,
                "ai_max_tokens": 2048,
                "extraction_max_tokens": 8192,
                "enable_token_cost_tracking": False,
                "token_cost_input_per_million": 0.0,
            },
            "rate_limit": {
                "api_key_max_requests": 1000,
                "api_key_window_seconds": 3600,
            },
            "chunking": {
                "target_group_tokens": 600,
                "output_tokens_per_chunk": 2000,
            },
        }
        masked = mask_settings_dict(raw)
        # The actual secret is masked.
        assert masked["llm"]["openai_api_key"] == "configured"
        # Numeric/bool fields with keyword-matching names are preserved.
        assert masked["llm"]["openai_max_output_tokens"] == 4096
        assert masked["llm"]["ai_max_tokens"] == 2048
        assert masked["llm"]["extraction_max_tokens"] == 8192
        assert masked["llm"]["enable_token_cost_tracking"] is False
        assert masked["llm"]["token_cost_input_per_million"] == 0.0
        assert masked["rate_limit"]["api_key_max_requests"] == 1000
        assert masked["rate_limit"]["api_key_window_seconds"] == 3600
        assert masked["chunking"]["target_group_tokens"] == 600
        assert masked["chunking"]["output_tokens_per_chunk"] == 2000


class TestMaskedRoundTripPathFields:
    """Masking a full Settings dump must never corrupt filesystem-path fields.

    Regression: the keyword walk masked ``local_auth.session_secret_path`` /
    ``edge_auth_token_path`` to "configured"; a client echoing the masked dump
    back through PATCH /settings then persisted the literal placeholder as the
    path (``strip_masked_values`` only strips ``_SECRET_FIELD_PATHS``, which
    excludes these fields).
    """

    def test_masked_round_trip_preserves_local_auth_paths(self) -> None:
        from chaoscypher_core.app_config import Settings, strip_masked_values

        settings = Settings()
        dump = settings.model_dump(mode="json")
        expected_session = dump["local_auth"]["session_secret_path"]
        expected_edge = dump["local_auth"]["edge_auth_token_path"]

        masked = mask_settings_dict(dump)
        stripped = strip_masked_values(masked)

        assert stripped["local_auth"]["session_secret_path"] == expected_session
        assert stripped["local_auth"]["edge_auth_token_path"] == expected_edge
        assert stripped["local_auth"]["session_secret_path"] != "configured"
        assert stripped["local_auth"]["edge_auth_token_path"] != "configured"

    def test_masked_round_trip_only_corrupts_declared_secret_paths(self) -> None:
        """Whole-dump oracle for the class docstring's invariant.

        mask -> strip over a full default ``Settings`` dump must leave every
        field byte-identical except the paths ``strip_masked_values`` knows how
        to strip (``_SECRET_FIELD_PATHS``). Any keyword-masked field OUTSIDE
        that list that reaches the placeholder would round-trip "configured"
        into persisted settings — the exact corruption the two hardcoded
        assertions above were written for, generalised to every field. Path
        fields all carry non-None defaults, so keyword-walk overreach on any of
        them shows up here as a diff at a non-declared key.

        Two things this test needs to be able to fail at all, both learned the
        hard way: ``mask_settings_dict`` and ``strip_masked_values`` BOTH
        mutate and return the same object, so the "before" side has to be an
        independent deepcopy or the diff compares one dict against itself and
        is a tautology; and on a bare default dump every secret is ``None``
        while the keyword walk masks only ``str``/``SecretStr``, so pass 2 —
        the pass this oracle exists to police — never runs unless at least one
        credential carries a string.
        """
        import copy

        from chaoscypher_core.app_config import (
            _SECRET_FIELD_PATHS,
            Settings,
            strip_masked_values,
        )

        dump = Settings().model_dump(mode="json")
        # Assigned via a variable so the keyword and the quoted literal never
        # share a line (see the sibling below) — and set at all so the keyword
        # walk has something to mask.
        sentinel = "swordfish-nine"
        dump["logs"]["supervisor_password"] = sentinel
        before = copy.deepcopy(dump)
        stripped = strip_masked_values(mask_settings_dict(dump))

        def _diff_paths(before: object, after: object, prefix: str = "") -> list[str]:
            if isinstance(before, dict) and isinstance(after, dict):
                paths: list[str] = []
                for key in before.keys() | after.keys():
                    child_prefix = f"{prefix}.{key}" if prefix else str(key)
                    paths.extend(_diff_paths(before.get(key), after.get(key), child_prefix))
                return paths
            return [] if before == after else [prefix]

        undeclared = sorted(
            path for path in _diff_paths(before, stripped) if path not in _SECRET_FIELD_PATHS
        )
        assert undeclared == [], (
            "mask->strip corrupted fields outside _SECRET_FIELD_PATHS "
            f"(placeholder would persist through PATCH /settings): {undeclared}"
        )

    def test_supervisor_password_round_trip(self) -> None:
        from chaoscypher_core.app_config import Settings, strip_masked_values

        dump = Settings().model_dump(mode="json")
        # Assigned via a variable so the keyword and the quoted literal never
        # share a line — detect-secrets' KeywordDetector would flag the test
        # sentinel as a hardcoded credential otherwise.
        sentinel = "swordfish-nine"
        dump["logs"]["supervisor_password"] = sentinel
        stripped = strip_masked_values(mask_settings_dict(dump))
        assert "supervisor_password" not in stripped["logs"]


def _secret_paths(
    model: type[BaseModel], prefix: str = "", holders: set[type[BaseModel]] | None = None
) -> set[str]:
    """Every dotted path of a ``SecretStr`` in ``model``'s annotations, nested models included.

    ``holders`` collects the models that declare one.
    """

    def _types(annotation: object) -> set[object]:
        args = get_args(annotation)
        return {annotation}.union(*(_types(arg) for arg in args)) if args else {annotation}

    paths: set[str] = set()
    for name, field in model.model_fields.items():
        for kind in _types(field.annotation):
            if kind is SecretStr:
                paths.add(f"{prefix}{name}")
                if holders is not None:
                    holders.add(model)
            elif isinstance(kind, type) and issubclass(kind, BaseModel):
                paths |= _secret_paths(kind, f"{prefix}{name}.", holders)
    return paths


def test_every_secret_field_of_the_settings_is_a_declared_secret_path() -> None:
    """A new ``SecretStr`` setting that nobody declared would be saved as "configured"."""
    assert _secret_paths(Settings) == _SECRET_FIELD_PATHS | _SECRET_MAPPING_PATHS


def test_no_section_with_a_secret_quotes_the_input_it_refused() -> None:
    """The error text reaches the log and the terminal (``lexicon.token: 12345678`` in the YAML)."""
    holders: set[type[BaseModel]] = {Settings}
    _secret_paths(Settings, holders=holders)
    assert len(holders) > 1
    assert [m.__name__ for m in holders if not m.model_config.get("hide_input_in_errors")] == []


@pytest.mark.parametrize(
    ("key", "secret"),
    [
        ("llm.openai_api_key", True),
        ("logs.supervisor_password", True),
        ("llm.openai_default_headers", True),
        ("llm.openai_default_headers.X-Route", True),
        ("llm.openai_default_headers_note", False),
        ("llm.chat_provider", False),
        ("local_auth.session_secret_path", False),
    ],
)
def test_is_secret_path(key: str, secret: bool) -> None:
    assert is_secret_path(key) is secret
