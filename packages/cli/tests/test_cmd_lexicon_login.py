# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for chaoscypher_cli.commands.lexicon.login (login/logout/whoami).

The sign-in lives in settings.yaml, where the web app reads it too. An ``auth.json`` of
an earlier version is taken over once.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from click.testing import CliRunner

from chaoscypher_cli.commands.lexicon.login import (
    _device_auth_flow,
    get_auth_config,
    get_lexicon_url,
    login,
    logout,
    whoami,
    why_not_signed_in,
)
from chaoscypher_core.exceptions import ExternalServiceError
from chaoscypher_core.services.lexicon import AuthConfig, LexiconClientError
from chaoscypher_core.services.lexicon.client import DeviceCodeResponse


HUB = "https://hub.example.com"
OTHER = "https://other.example.com"
RUN = "chaoscypher_cli.commands.lexicon.login.asyncio.run"


@pytest.fixture(autouse=True)
def data_dir(isolated_settings: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data directory whose settings name no hub, and an empty config directory."""
    monkeypatch.delenv("LEXICON_URL", raising=False)
    (isolated_settings / "config").mkdir()
    return isolated_settings


def _stored(data_dir: Path) -> dict[str, Any]:
    file = data_dir / "settings.yaml"
    if not file.exists():
        return {}
    return yaml.safe_load(file.read_text(encoding="utf-8")).get("lexicon") or {}


def _write_auth(data_dir: Path, **fields: object) -> Path:
    """Write the sign-in file of an earlier version and return its path."""
    auth_file = data_dir / "config" / "auth.json"
    auth_file.write_text(json.dumps(fields), encoding="utf-8")
    return auth_file


def _login_with_token(*args: str) -> str:
    result = CliRunner().invoke(login, ["--token", *(args or ("made-up",))], input="alice\n")
    assert result.exit_code == 0, result.output
    return result.output


def _stub_asyncio_run(
    result: object = None, raises: BaseException | None = None
) -> Callable[[Coroutine[Any, Any, Any]], object]:
    """Build an ``asyncio.run`` replacement that closes the received coroutine.

    ``login()`` constructs the real ``_device_auth_flow(...)`` coroutine at the
    call site; patching ``asyncio.run`` with a plain ``Mock`` leaves that
    coroutine un-awaited and leaks ``RuntimeWarning: coroutine ... was never
    awaited`` into unrelated tests. Close it explicitly before returning (or
    raising) the stubbed outcome.
    """

    def run(coro: Coroutine[Any, Any, Any]) -> object:
        coro.close()
        if raises is not None:
            raise raises
        return result

    return run


# ---------------------------------------------------------------------------
# login
# ---------------------------------------------------------------------------


def test_nothing_is_stored_at_first(data_dir: Path) -> None:
    assert get_auth_config() is None
    assert why_not_signed_in() == "Not logged in"
    # Reading does not create a settings file.
    assert not (data_dir / "settings.yaml").exists()


def test_login_with_a_token_is_kept_in_the_settings(data_dir: Path) -> None:
    output = _login_with_token("made-up", "--url", HUB)
    assert "alice" in output
    assert "settings.yaml" in output
    assert "made-up" not in output
    assert _stored(data_dir) == {
        "url": HUB,
        "token": "made-up",
        "username": "alice",
        "signed_in_hub": HUB,
    }
    auth = get_auth_config()
    assert auth is not None
    assert (auth.token, auth.username, auth.hub) == ("made-up", "alice", HUB)
    assert get_lexicon_url() == HUB


def test_login_uses_the_hub_in_the_settings(data_dir: Path) -> None:
    (data_dir / "settings.yaml").write_text(f"lexicon:\n  url: {HUB}\n", encoding="utf-8")
    _login_with_token()
    assert _stored(data_dir)["signed_in_hub"] == HUB


def test_login_says_when_the_environment_names_another_hub(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEXICON_URL", OTHER)
    output = _login_with_token("made-up", "--url", HUB)
    assert f"LEXICON_URL still points to {OTHER}" in " ".join(output.split())
    assert get_auth_config() is None


def test_login_says_when_the_environment_has_a_token(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_LEXICON__TOKEN", "from-env")
    monkeypatch.setenv("CHAOSCYPHER_LEXICON__SIGNED_IN_HUB", HUB)
    output = " ".join(_login_with_token("made-up", "--url", HUB).split())
    assert "environment variable" in output
    assert "from-env" not in output


def test_no_login_over_plain_http_to_a_public_hub(data_dir: Path) -> None:
    for how in (["--token", "made-up"], ["--no-browser"]):
        result = CliRunner().invoke(login, [*how, "--url", "http://8.8.8.8"], input="alice\n")
        assert result.exit_code == 1
        assert "https" in result.output
        assert "Traceback" not in result.output
    assert _stored(data_dir) == {}


def test_device_login_is_kept(data_dir: Path) -> None:
    auth = AuthConfig(token="device", username="carol", refresh_token="again")
    with patch(RUN, new=_stub_asyncio_run(result=auth)):
        result = CliRunner().invoke(login, [])
    assert result.exit_code == 0, result.output
    assert "carol" in result.output
    stored = _stored(data_dir)
    assert stored["token"] == "device"
    assert "refresh_token" not in stored


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (LexiconClientError(status_code=408, message="x"), "timed out"),
        (LexiconClientError(status_code=403, message="x"), "denied"),
        (LexiconClientError(status_code=410, message="x"), "expired"),
        (LexiconClientError(status_code=500, message="x"), "authentication failed"),
        (ExternalServiceError(service_name="Lexicon", reason="refused"), "cannot reach"),
        (KeyboardInterrupt(), "cancelled"),
    ],
)
def test_a_failed_device_login_says_why(data_dir: Path, raised: BaseException, said: str) -> None:
    with patch(RUN, new=_stub_asyncio_run(raises=raised)):
        result = CliRunner().invoke(login, [])
    assert result.exit_code == 1
    assert said in result.output.lower()
    assert _stored(data_dir) == {}


# ---------------------------------------------------------------------------
# logout and whoami
# ---------------------------------------------------------------------------


def test_logout(data_dir: Path) -> None:
    _login_with_token("made-up", "--url", HUB)
    result = CliRunner().invoke(logout)
    assert result.exit_code == 0, result.output
    assert "alice" in result.output
    assert _stored(data_dir) == {"url": HUB}


def test_logout_when_not_logged_in() -> None:
    result = CliRunner().invoke(logout)
    assert result.exit_code == 0, result.output
    assert "Not logged in" in result.output


def test_logout_removes_a_login_for_another_hub(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login_with_token("made-up", "--url", HUB)
    monkeypatch.setenv("LEXICON_URL", OTHER)
    result = CliRunner().invoke(logout)
    assert result.exit_code == 0, result.output
    assert "token" not in _stored(data_dir)


def test_logout_says_when_the_environment_has_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAOSCYPHER_LEXICON__TOKEN", "from-env")
    monkeypatch.setenv("CHAOSCYPHER_LEXICON__URL", HUB)
    monkeypatch.setenv("CHAOSCYPHER_LEXICON__SIGNED_IN_HUB", HUB)
    result = CliRunner().invoke(logout)
    assert result.exit_code == 1
    assert "environment variable" in result.output


def test_whoami(data_dir: Path) -> None:
    result = CliRunner().invoke(whoami)
    assert "Not logged in" in result.output
    # The login command lives under the lexicon group — there is no
    # top-level `chaoscypher login`, so the hint must name the real path.
    assert "chaoscypher lexicon login" in result.output

    _login_with_token("made-up", "--url", HUB)
    result = CliRunner().invoke(whoami)
    assert result.exit_code == 0, result.output
    assert "alice" in result.output
    assert "hub.example.com" in result.output
    assert "Note:" not in result.output


def test_whoami_says_when_the_login_is_not_sent(data_dir: Path) -> None:
    (data_dir / "settings.yaml").write_text(
        "lexicon: {url: 'http://8.8.8.8', token: made-up, signed_in_hub: 'http://8.8.8.8'}\n",
        encoding="utf-8",
    )
    assert "not sent to the hub" in CliRunner().invoke(whoami).output


def test_an_expired_login_says_so(data_dir: Path) -> None:
    auth = AuthConfig(token="old", username="carol", expires_at="2020-01-01T00:00:00Z")
    with patch(RUN, new=_stub_asyncio_run(result=auth)):
        CliRunner().invoke(login, [])
    assert get_auth_config() is None
    assert why_not_signed_in() == "Your login has expired"
    assert "has expired" in CliRunner().invoke(whoami).output


# ---------------------------------------------------------------------------
# Sign-in files of earlier versions
# ---------------------------------------------------------------------------


def test_an_old_sign_in_is_taken_over_once(data_dir: Path) -> None:
    old = _write_auth(data_dir, lexicon_url=HUB, token="old", refresh_token="r", username="bob")
    auth = get_auth_config()
    assert auth is not None
    assert (auth.token, auth.refresh_token, auth.username) == ("old", None, "bob")
    assert get_lexicon_url() == HUB
    assert not old.exists()


def test_an_old_sign_in_does_not_change_a_hub_somebody_chose(data_dir: Path) -> None:
    (data_dir / "settings.yaml").write_text(f"lexicon:\n  url: {OTHER}\n", encoding="utf-8")
    old = _write_auth(data_dir, lexicon_url=HUB, token="old", username="bob")
    assert get_auth_config() is None
    assert get_lexicon_url() == OTHER
    assert old.exists()
    assert "auth.json" in CliRunner().invoke(whoami).output
    # A new login ends it.
    _login_with_token()
    assert get_auth_config() is not None
    assert not old.exists()


def test_an_old_sign_in_does_not_replace_a_newer_one(data_dir: Path) -> None:
    _login_with_token("new", "--url", HUB)
    old = _write_auth(data_dir, lexicon_url=HUB, token="old", username="bob")
    auth = get_auth_config()
    assert auth is not None
    assert auth.token == "new"
    assert not old.exists()


@pytest.mark.parametrize("content", ["{", "[]", '{"token": 5}'])
def test_an_old_file_nobody_can_read_stays(data_dir: Path, content: str) -> None:
    old = data_dir / "config" / "auth.json"
    old.write_text(content, encoding="utf-8")
    assert get_auth_config() is None
    assert old.exists()


def test_an_old_sign_in_stays_when_it_cannot_be_saved(data_dir: Path) -> None:
    old = _write_auth(data_dir, lexicon_url=HUB, token="old", username="bob")
    with patch(
        "chaoscypher_core.app_config.manager.atomic_secret_write", side_effect=OSError("read-only")
    ):
        assert get_auth_config() is None
    assert old.exists()


def test_a_stale_credentials_file_is_named(data_dir: Path) -> None:
    (data_dir / "config" / "credentials.json").write_text(
        json.dumps({"token": "stale", "username": "old"}), encoding="utf-8"
    )
    result = CliRunner().invoke(whoami)
    assert result.exit_code == 0, result.output
    assert "credentials.json" in result.output
    # The stale file is NOT read as a live session.
    assert "Not logged in" in result.output

    _login_with_token()
    assert "credentials.json" not in CliRunner().invoke(whoami).output


# ---------------------------------------------------------------------------
# _device_auth_flow direct tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("complete_uri", "no_browser", "answer", "opened"),
    [
        ("https://hub.example.com/auth?code=XYZ", False, True, True),
        ("https://hub.example.com/auth?code=XYZ", True, AssertionError("asked"), False),
        (None, False, False, False),
        ("https://hub.example.com/auth?code=XYZ", False, Exception("no terminal"), False),
    ],
    ids=["browser", "no-browser", "code-shown", "no-terminal"],
)
async def test_device_auth_flow(
    complete_uri: str | None, no_browser: bool, answer: object, opened: bool
) -> None:
    client = AsyncMock()
    client.request_device_code.return_value = DeviceCodeResponse(
        device_code="DEVCODE",
        user_code="USRCODE",
        verification_uri="https://hub.example.com/auth",
        verification_uri_complete=complete_uri,
        expires_in=300,
        interval=5,
    )
    client.poll_device_token.return_value = AuthConfig(token="flow", username="eve")
    client.__aenter__.return_value = client
    client.__aexit__.return_value = False

    with (
        patch("chaoscypher_cli.commands.lexicon.login.LexiconClient", return_value=client),
        patch("chaoscypher_cli.commands.lexicon.login.Confirm.ask", side_effect=[answer]) as ask,
        patch("chaoscypher_cli.commands.lexicon.login.webbrowser.open") as browser,
    ):
        result = await _device_auth_flow(HUB, no_browser=no_browser)

    assert result.token == "flow"
    assert browser.called is opened
    assert ask.called is not no_browser
