# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Regression tests for PATCH /settings typed-body validation.

The DTO's allowlist is derived from ``Settings.model_fields`` so it
cannot drift from the real model. These tests assert:

- Any real top-level Settings key is accepted.
- Unknown keys (typos, stale references from old refactors) are rejected.
- ``model_dump(exclude_unset=True, exclude_none=True)`` still produces a
  sparse dict for ``ConfigManager.update_settings``.
- A round-trip from ``GET /settings`` (whole object) validates — this is
  the frontend pattern that used to 422.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from chaoscypher_core.app_config import (
    LocalAuthSettings,
    Settings,
    mask_settings_dict,
    strip_masked_values,
)
from chaoscypher_core.app_config.manager import ConfigManager
from chaoscypher_cortex.features.settings.models import SettingsUpdateRequest
from chaoscypher_cortex.features.settings.service import SettingsService


def test_rejects_unknown_top_level_key() -> None:
    """Unknown keys fail validation with an actionable message."""
    with pytest.raises(ValidationError) as excinfo:
        SettingsUpdateRequest.model_validate({"unknown_key": "oops"})

    assert "unknown_key" in str(excinfo.value)


def test_accepts_known_nested_group() -> None:
    """A partial update with a real group is accepted and preserved."""
    req = SettingsUpdateRequest.model_validate({"llm": {"chat_provider": "ollama"}})
    dumped = req.model_dump(exclude_none=True, exclude_unset=True)
    assert dumped == {"llm": {"chat_provider": "ollama"}}


def test_accepts_local_auth_group() -> None:
    """local_auth is the real group name (not the stale 'auth')."""
    req = SettingsUpdateRequest.model_validate({"local_auth": {"cookie_secure": True}})
    dumped = req.model_dump(exclude_none=True, exclude_unset=True)
    assert dumped == {"local_auth": {"cookie_secure": True}}


def test_rejects_stale_auth_group() -> None:
    """'auth' was renamed to 'local_auth'; the old name must be rejected."""
    with pytest.raises(ValidationError) as excinfo:
        SettingsUpdateRequest.model_validate({"auth": {"enabled": False}})
    assert "auth" in str(excinfo.value)


def test_rejects_top_level_enable_auto_embedding() -> None:
    """This field lives under ``search``; the top-level alias was stale."""
    with pytest.raises(ValidationError):
        SettingsUpdateRequest.model_validate({"enable_auto_embedding": True})


def test_typo_in_group_name_rejected() -> None:
    """'llmm' (typo of 'llm') is rejected, not silently ignored."""
    with pytest.raises(ValidationError):
        SettingsUpdateRequest.model_validate({"llmm": {"chat_provider": "ollama"}})


def test_accepts_full_settings_round_trip() -> None:
    """Frontend sends the whole GET /settings payload back on save.

    Every real top-level Settings key must be accepted so the round-trip
    doesn't 422. Regression test for the Models-tab save failure.
    Security-protected keys (see below) are silently stripped, not 422'd,
    so the full-object save keeps working.
    """
    protected = {"dev_mode", "tls", "paths"}
    full_dump = Settings().model_dump()
    req = SettingsUpdateRequest.model_validate(full_dump)
    dumped = req.model_dump(exclude_none=True, exclude_unset=True)
    # Every key we sent should come back (minus None values and protected keys).
    for key in full_dump:
        if full_dump[key] is not None and key not in protected:
            assert key in dumped, f"Round-trip lost key: {key}"


def test_dev_mode_is_stripped_not_applied() -> None:
    """dev_mode must not be settable via the API (disables auth + bricks restart)."""
    req = SettingsUpdateRequest.model_validate(
        {"dev_mode": True, "llm": {"chat_provider": "ollama"}}
    )
    dumped = req.model_dump(exclude_none=True, exclude_unset=True)
    assert "dev_mode" not in dumped
    assert dumped == {"llm": {"chat_provider": "ollama"}}


def test_local_auth_secret_fields_are_stripped() -> None:
    """Auth secrets/paths are managed by the auth flow, not the generic PATCH."""
    req = SettingsUpdateRequest.model_validate(
        {
            "local_auth": {
                "cookie_secure": True,
                "edge_auth_token": "leaked-token",
                "edge_auth_header": "X-Renamed-Trust-Header",
                "session_secret_path": "/evil/path",
                "credentials_path": "/evil/creds",
            }
        }
    )
    dumped = req.model_dump(exclude_none=True, exclude_unset=True)
    assert dumped == {"local_auth": {"cookie_secure": True}}


def test_a_save_does_not_touch_whose_hub_sign_in_it_is() -> None:
    """The page sends the whole object back, maybe from before the sign-in."""
    req = SettingsUpdateRequest.model_validate(
        {
            "lexicon": {
                "timeout": 61,
                "username": "somebody",
                "refresh_token": "made-up",
                "expires_at": "2030-01-01",
                "signed_in_hub": "https://other.example",
            }
        }
    )
    assert req.model_dump(exclude_none=True, exclude_unset=True) == {"lexicon": {"timeout": 61}}


def _local_auth_plumbing_fields() -> list[str]:
    """Every ``local_auth`` field the generic PATCH must never set.

    Derived from the settings model, not hand-listed: any secret
    (``SecretStr``) or file location (``Path``) belongs to the auth setup
    flow, plus the trust-header name. A new secret or path field joins this
    list automatically and fails the test below until it is protected.
    """
    fields = ["edge_auth_header"]
    for name, info in LocalAuthSettings.model_fields.items():
        annotation = str(info.annotation)
        if "Path" in annotation or "SecretStr" in annotation:
            fields.append(name)
    return sorted(fields)


def test_local_auth_plumbing_fields_cover_edge_auth_token_path() -> None:
    """Guard the derivation itself: the nginx->Cortex token path is in it."""
    assert "edge_auth_token_path" in _local_auth_plumbing_fields()


@pytest.mark.parametrize("field", _local_auth_plumbing_fields())
def test_every_local_auth_plumbing_field_is_stripped(field: str) -> None:
    """A PATCH cannot re-point auth plumbing (e.g. the edge-token file)."""
    req = SettingsUpdateRequest.model_validate(
        {"local_auth": {"cookie_secure": True, field: "/evil/value"}}
    )
    dumped = req.model_dump(exclude_none=True, exclude_unset=True)
    assert dumped == {"local_auth": {"cookie_secure": True}}


@pytest.mark.parametrize(
    "bad_name",
    ["../../../tmp/pwn", "a/b", "", ".", "..", "a" * 65, "a\\b"],
)
def test_current_database_traversal_forms_rejected(bad_name: str) -> None:
    """current_database feeds raw path joins — traversal forms must 422 at the DTO."""
    with pytest.raises(ValidationError):
        SettingsUpdateRequest.model_validate({"current_database": bad_name})


@pytest.mark.parametrize("good_name", ["default", "my-db_2", "research-2026"])
def test_current_database_legitimate_names_accepted(good_name: str) -> None:
    """Every name create_database would accept passes the DTO check."""
    req = SettingsUpdateRequest.model_validate({"current_database": good_name})
    assert req.model_dump()["current_database"] == good_name


def _file_locations() -> list[str]:
    """Every setting that says where a file or folder is, as ``section.field``.

    Derived from the settings model: a new path setting joins the list by its type or
    its name and fails the test below until the PATCH drops it.
    """
    suffixes = ("_dir", "_path", "_subdir", "_filename", "_conf")
    not_a_location = {"lexicon.api_path"}  # the path of a web address
    found = []
    for section, info in Settings.model_fields.items():
        fields = getattr(info.annotation, "model_fields", {})
        for name, field in fields.items():
            if name == "dir" or name.endswith(suffixes) or "Path" in str(field.annotation):
                found.append(f"{section}.{name}")
    return sorted(set(found) - not_a_location)


@pytest.mark.parametrize("location", _file_locations())
def test_no_file_location_can_be_changed(location: str) -> None:
    """A location is the deployment's: through the PATCH it would be an arbitrary write.

    ``tls`` was one: ``POST /settings/tls/custom`` wrote the certificate where the
    setting said, and ``DELETE /settings/tls`` removed what was there.
    """
    section, _, field = location.partition(".")
    body = {section: {field: "/evil"}} if field else {section: "/evil"}
    dumped = SettingsUpdateRequest.model_validate(body).model_dump(exclude_unset=True)
    assert "/evil" not in str(dumped)


def _warned(sent: dict[str, object]) -> list[str]:
    """The settings the answer names as left alone."""
    service = SettingsService.__new__(SettingsService)
    ignored = SettingsUpdateRequest.model_validate(sent).ignored
    return [w.field for w in service.get_ignored_warnings(ignored, Settings())]


def test_a_protected_setting_sent_with_another_value_is_named() -> None:
    sent = {
        "dev_mode": not Settings().dev_mode,
        "tls": {"cert_dir": "/srv/other"},
        "backup": {"backup_dir": "/srv/other", "enabled": True},
        "local_auth": {"edge_auth_token": "made-up"},
    }
    assert _warned(sent) == [
        "dev_mode",
        "tls.cert_dir",
        "local_auth.edge_auth_token",
        "backup.backup_dir",
    ]


def test_saving_all_settings_back_names_nothing() -> None:
    """The app does so on every save; its answer is the masked JSON."""
    assert _warned(mask_settings_dict(Settings().model_dump(mode="json"))) == []


def test_null_for_one_entry_of_a_map_reaches_the_save(tmp_path: Path) -> None:
    """Null removes the entry, so the request must not drop it on the way."""
    manager = ConfigManager(tmp_path / "settings.yaml")
    manager.update_settings({"llm": {"openai_default_headers": {"X-Old": "a", "X-Kept": "b"}}})

    req = SettingsUpdateRequest.model_validate({"llm": {"openai_default_headers": {"X-Old": None}}})
    update = req.model_dump(exclude_none=True, exclude_unset=True)
    strip_masked_values(update)

    saved = manager.update_settings(update)
    assert list(saved.llm.openai_default_headers) == ["X-Kept"]
