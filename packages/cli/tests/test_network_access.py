# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Who may reach the server: the setup question, the command, and where ``serve`` listens."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from chaoscypher_cli.commands import setup as setup_command
from chaoscypher_cli.commands.network_access import network_access
from chaoscypher_cli.commands.runtime import serve
from chaoscypher_core.app_config import Settings, get_config_manager, get_settings, reload_settings
from chaoscypher_core.services.local_auth import CredentialsFile
from chaoscypher_core.utils.network_access import NetworkAccess, Surroundings


UNANSWERED, HERE, HOME = (
    NetworkAccess.UNANSWERED,
    NetworkAccess.THIS_COMPUTER,
    NetworkAccess.HOME_NETWORK,
)


def _save(access: NetworkAccess) -> None:
    get_config_manager().update_settings({"security": {"network_access": access}})


# --- setup --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("current", "default"), [(UNANSWERED, False), (HERE, False), (HOME, True)])
def test_enter_means_no_or_the_answer_before(current: NetworkAccess, default: bool) -> None:
    settings = Settings()
    settings.security.network_access = current
    asked: dict[str, Any] = {}

    def ask(question: str, **options: Any) -> bool:
        asked.update(options)
        return bool(options["default"])

    with patch.object(setup_command.Confirm, "ask", side_effect=ask):
        answer = setup_command._ask_network_access(settings)
    assert asked["default"] is default
    assert answer is (HOME if default else HERE)


@pytest.mark.parametrize("sign", ["setup completed", "account"])
@pytest.mark.parametrize(("typed", "answer"), [("", None), ("yes", HOME), ("no", HERE)])
def test_an_installation_from_before_the_question_keeps_what_it_has(
    sign: str,
    typed: str,
    answer: NetworkAccess | None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = Settings(setup_completed=sign == "setup completed")
    if sign == "account":
        CredentialsFile(settings.local_auth.credentials_path).initialize("admin", "a-Password-1")
    monkeypatch.setattr("builtins.input", lambda *_: typed)
    assert setup_command._ask_network_access(settings) is answer
    said = " ".join(capsys.readouterr().out.split())
    assert "It answers to localhost, 127.0.0.1, ::1, and does not check which computer" in said
    assert "Enter keeps it like that" in said
    assert setup_command._network_access_without_questions(settings) is None


@pytest.mark.parametrize(
    ("current", "completed", "answer"),
    [
        (UNANSWERED, False, HERE),
        (UNANSWERED, True, None),  # from before the question: nothing changes
        (HERE, False, None),
        (HOME, True, None),
    ],
)
def test_a_run_without_questions(
    current: NetworkAccess, completed: bool, answer: NetworkAccess | None
) -> None:
    settings = Settings(setup_completed=completed)
    settings.security.network_access = current
    assert setup_command._network_access_without_questions(settings) is answer


def test_setup_without_questions_saves_the_answer_and_says_how_to_change_it() -> None:
    result = CliRunner().invoke(setup_command.setup, ["--non-interactive", "--provider", "ollama"])
    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "Only this computer can reach this installation" in said
    assert "chaoscypher network-access home-network" in said
    assert get_settings().security.network_access is HERE


# --- the command ----------------------------------------------------------------------------------


def test_the_command_shows_and_changes_the_answer() -> None:
    changed = CliRunner().invoke(network_access, ["home-network"])
    assert changed.exit_code == 0, changed.output
    assert "Restart `chaoscypher serve`" in changed.output
    assert get_settings().security.network_access is HOME
    shown = CliRunner().invoke(network_access, [])
    assert "Other computers on the home network can reach" in shown.output


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("CHAOSCYPHER_SECURITY__NETWORK_ACCESS", "this_computer"),
        ("CHAOSCYPHER_SECURITY", '{network_access="this_computer"}'),
    ],
)
def test_an_environment_variable_that_wins_is_said(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    result = CliRunner().invoke(network_access, ["home-network"])
    assert result.exit_code == 1
    assert f"variable {variable} sets this" in " ".join(result.output.split())


# --- serve ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("access", "named", "has_sign_in", "address"),
    [
        (UNANSWERED, None, True, "localhost"),
        (HERE, None, True, "localhost"),
        (HOME, None, True, "0.0.0.0"),
        (HOME, None, False, "localhost"),  # the fallback server has no sign-in
        (HERE, "0.0.0.0", True, "0.0.0.0"),
        (HOME, "192.168.1.5", False, "192.168.1.5"),
    ],
)
def test_where_serve_listens(
    access: NetworkAccess, named: str | None, has_sign_in: bool, address: str
) -> None:
    _save(access)
    assert serve._listen_on(named, has_sign_in=has_sign_in) == address


@pytest.mark.parametrize("container", [False, True])
def test_serve_promises_only_what_it_can_keep(
    container: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """In a container the server cannot tell callers apart: the published port decides."""
    monkeypatch.setattr(serve, "in_container", lambda: container)
    _save(HERE)
    assert serve._listen_on("0.0.0.0", has_sign_in=True) == "0.0.0.0"
    said = " ".join(capsys.readouterr().out.split())
    assert ("only this computer is let in" in said) is not container
    assert ("published port decides" in said) is container
    assert ("publish the port on 127.0.0.1" in said) is container


def test_serve_stays_on_this_computer_when_dev_mode_switches_the_sign_in_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DEV_MODE", "true")
    reload_settings()
    _save(HOME)
    assert serve._listen_on(None, has_sign_in=True) == "localhost"
    assert "DEV_MODE" in capsys.readouterr().out
    assert serve._listen_on("0.0.0.0", has_sign_in=True) == "0.0.0.0"


BARE = Surroundings(container=False)
CONTAINER = Surroundings(container=True, sees_callers=False)


@pytest.mark.parametrize(
    ("place", "access", "caller", "host", "status"),
    [
        (BARE, HERE, "127.0.0.1", "localhost", 200),
        (BARE, HERE, "192.168.1.77", "localhost", 403),
        (BARE, HERE, "127.0.0.1", "192.168.1.5", 421),
        (BARE, HOME, "192.168.1.77", "192.168.1.5", 200),
        (BARE, HOME, "192.168.1.77", "rebound.example", 421),
        (BARE, UNANSWERED, "192.168.1.77", "localhost", 200),
        # In a container the address says nothing, so nobody is refused for it: there the
        # published port is the border. Host names and forwarding headers still count.
        (CONTAINER, HERE, "192.168.1.77", "localhost", 200),
        (CONTAINER, HERE, "192.168.1.77", "192.168.1.5", 421),
        (CONTAINER, HOME, "192.168.1.77", "rebound.example", 421),
    ],
)
def test_the_fallback_server_follows_the_answer(
    monkeypatch: pytest.MonkeyPatch,
    place: Surroundings,
    access: NetworkAccess,
    caller: str,
    host: str,
    status: int,
) -> None:
    monkeypatch.setattr("chaoscypher_core.utils.network_access.read_surroundings", lambda: place)
    _save(access)
    client = TestClient(serve._build_fallback_app("default"), client=(caller, 1))
    assert client.get("/health", headers={"host": host}).status_code == status
    if access is HERE:
        passed_on = {"host": "localhost", "x-forwarded-for": caller}
        assert client.get("/health", headers=passed_on).status_code == 403
