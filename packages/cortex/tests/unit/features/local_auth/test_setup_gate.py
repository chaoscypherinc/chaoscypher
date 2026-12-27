# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Who may create the account of a new installation, on the real app with every middleware."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from chaoscypher_core.app_config import get_config_manager, get_settings, reload_settings
from chaoscypher_core.services.local_auth import CredentialsFile
from chaoscypher_core.utils.network_access import NetworkAccess, PublishedOn, Surroundings
from chaoscypher_cortex.shared.middleware import NetworkAccessMiddleware


if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI

LAN = "192.168.1.77"
ENGINE = "172.17.0.1"
BARE = Surroundings(container=False)
STATED = Surroundings(
    container=True, published_on=PublishedOn.THIS_COMPUTER, indistinct=frozenset({ENGINE})
)
UNSTATED = Surroundings(container=True, indistinct=frozenset({ENGINE}))
SETUP = "/api/v1/auth/setup"
STATUS = "/api/v1/auth/status"
SETTINGS = "/api/v1/settings"
BODY = {
    "username": "admin",
    "password": "a-Password-1",  # gitleaks:allow (made up)  # pragma: allowlist secret
    "network_access": "this_computer",
}


class _House:
    """One new installation: the real app at a place, and what was shown at the server."""

    def __init__(self, app: FastAPI, place: Surroundings) -> None:
        self.app = app
        self.shown: list[str] = []
        self.gate = app.state.setup_gate
        self.gate._place = lambda: place
        self.gate._show = lambda code: self.shown.append(code.ensure())
        for middleware in app.user_middleware:
            if middleware.cls is NetworkAccessMiddleware:
                middleware.kwargs["place_provider"] = lambda: place

    def device(self, address: str, host: str = "localhost") -> TestClient:
        return TestClient(self.app, client=(address, 50000), base_url=f"http://{host}")

    @property
    def code(self) -> str:
        return self.gate._code.ensure()


@pytest.fixture
def house() -> Callable[[Surroundings], _House]:
    """Build the installation; the data directory is this test's own, so there is no account."""
    from chaoscypher_cortex.app_factory import create_app

    return lambda place: _House(create_app(), place)


def _access() -> NetworkAccess:
    return get_settings().security.network_access


# --- the ordinary install -------------------------------------------------------------------


@pytest.mark.parametrize(("place", "address"), [(BARE, "127.0.0.1"), (STATED, ENGINE)])
def test_the_ordinary_install_asks_for_no_code(
    house: Callable[[Surroundings], _House], place: Surroundings, address: str
) -> None:
    home = house(place)
    home.gate.at_start()
    browser = home.device(address)
    assert browser.get(STATUS).json()["setup_code_needed"] is False
    assert browser.post(SETUP, json=BODY).status_code == 201
    assert home.shown == []
    # From here on: this computer is served, another device is not.
    assert _access() is NetworkAccess.THIS_COMPUTER
    assert browser.get(STATUS).json()["authenticated"] is True
    assert home.device(LAN).get(STATUS).status_code == 403


# --- somebody else first ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("place", "address", "host", "headers"),
    [
        (BARE, LAN, "192.168.1.5", {}),
        (STATED, LAN, "192.168.1.5", {}),
        (STATED, ENGINE, "192.168.1.5", {}),
        (UNSTATED, ENGINE, "localhost", {}),
        (BARE, "127.0.0.1", "rebound.example", {}),
        (BARE, "127.0.0.1", "localhost", {"X-Forwarded-For": "127.0.0.1"}),
        (BARE, LAN, "localhost", {"X-Real-IP": "127.0.0.1"}),
    ],
)
def test_nobody_else_makes_the_account_without_the_code(
    house: Callable[[Surroundings], _House],
    place: Surroundings,
    address: str,
    host: str,
    headers: dict[str, str],
) -> None:
    home = house(place)
    stranger = home.device(address, host)
    status = stranger.get(STATUS, headers=headers)
    assert status.json()["setup_code_needed"] is True
    body = {**BODY, "network_access": "home_network"}
    without = stranger.post(SETUP, json=body, headers=headers)
    wrong = stranger.post(SETUP, json={**body, "setup_code": "AAAAA-AAAAA"}, headers=headers)
    assert (without.status_code, wrong.status_code) == (403, 403)
    assert "SETUP_CODE_NEEDED" in without.text
    assert "SETUP_CODE_WRONG" in wrong.text
    # The answers never hold the code; the person at the server saw it once.
    assert home.shown == [home.code]
    for answer in (status, without, wrong):
        assert home.code not in answer.text
    assert _access() is NetworkAccess.UNANSWERED
    assert not home.gate._has_account()


def test_with_the_code_another_device_sets_it_up_for_the_home_network(
    house: Callable[[Surroundings], _House],
) -> None:
    home = house(UNSTATED)
    home.gate.at_start()
    assert home.shown == [home.code]
    laptop = home.device(LAN, "nas.lan")
    body = {**BODY, "network_access": "home_network", "setup_code": home.code.lower()}
    used = home.code
    assert laptop.post(SETUP, json=body).status_code == 201
    assert "nas.lan" in get_settings().security.allowed_hosts
    assert laptop.get(STATUS).json()["authenticated"] is True
    assert home.device(LAN, "rebound.example").get(STATUS).status_code == 421
    # The code is gone with the account.
    assert home.gate._code.read() is None
    assert home.code != used


def test_a_device_that_would_lock_itself_out_is_told_first(
    house: Callable[[Surroundings], _House],
) -> None:
    home = house(BARE)
    laptop = home.device(LAN, "192.168.1.5")
    body = {**BODY, "setup_code": home.code}
    told = laptop.post(SETUP, json=body)
    assert told.status_code == 409
    assert "WOULD_LOSE_ACCESS" in told.text
    assert _access() is NetworkAccess.UNANSWERED
    assert laptop.post(SETUP, json={**body, "accept_losing_access": True}).status_code == 201
    assert laptop.get(STATUS).status_code in {403, 421}
    assert home.device("127.0.0.1").get(STATUS).status_code == 200


def test_a_second_setup_changes_nothing(house: Callable[[Surroundings], _House]) -> None:
    home = house(BARE)
    here = home.device("127.0.0.1")
    assert here.post(SETUP, json=BODY).status_code == 201
    again = here.post(SETUP, json={**BODY, "username": "second", "network_access": "home_network"})
    assert again.status_code == 409
    assert _access() is NetworkAccess.THIS_COMPUTER


def test_an_account_that_cannot_be_made_leaves_no_answer(
    house: Callable[[Surroundings], _House], monkeypatch: pytest.MonkeyPatch
) -> None:
    from chaoscypher_cortex.features.local_auth.service import LocalAuthService

    def full_disk(*_args: object) -> None:
        raise OSError("no space left")

    home = house(BARE)
    monkeypatch.setattr(LocalAuthService, "setup", full_disk)
    browser = TestClient(
        home.app,
        client=("127.0.0.1", 1),
        base_url="http://localhost",
        raise_server_exceptions=False,
    )
    assert browser.post(SETUP, json=BODY).status_code == 500
    assert _access() is NetworkAccess.UNANSWERED


@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded"])
def test_a_web_page_elsewhere_cannot_send_the_setup(
    house: Callable[[Surroundings], _House], content_type: str | None
) -> None:
    """A page can post these types to localhost without a preflight; none makes an account."""
    here = house(BARE).device("127.0.0.1")
    headers = {"Origin": "http://evil.example"}
    if content_type:
        headers["Content-Type"] = content_type
    sent = here.post(SETUP, content=json.dumps(BODY), headers=headers)
    assert sent.status_code == 422
    assert here.get(STATUS).json()["setup_needed"] is True


# --- wrong codes -----------------------------------------------------------------------------


def test_wrong_codes_from_a_shared_address_do_not_lock_the_right_one_out(
    house: Callable[[Surroundings], _House],
) -> None:
    home = house(UNSTATED)
    everybody = home.device(ENGINE)
    wrong = {**BODY, "setup_code": "AAAAA-AAAAA"}
    answers = [everybody.post(SETUP, json=wrong) for _ in range(12)]
    assert [answer.status_code for answer in answers] == [403] * 10 + [429] * 2
    assert answers[-1].headers["Retry-After"] == "60"
    # No code at all is no guess, and is told what is missing.
    assert everybody.post(SETUP, json=BODY).status_code == 403
    assert everybody.post(SETUP, json={**BODY, "setup_code": home.code}).status_code == 201


def test_the_limit_holds_for_every_code_when_somebody_chose_it(
    house: Callable[[Surroundings], _House], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_SETUP_CODE", "my-own-code-1")
    everybody = house(UNSTATED).device(ENGINE)
    for _ in range(10):
        everybody.post(SETUP, json={**BODY, "setup_code": "my-own-code-2"})
    right = everybody.post(SETUP, json={**BODY, "setup_code": "my-own-code-1"})
    wrong = everybody.post(SETUP, json={**BODY, "setup_code": "my-own-code-3"})
    assert (right.status_code, wrong.status_code) == (429, 429)
    assert right.json() == wrong.json()


# --- the environment wins, and another process may be first ------------------------------------


@pytest.mark.parametrize(
    ("variable", "value", "answer", "host"),
    [
        ("CHAOSCYPHER_SECURITY__NETWORK_ACCESS", "home_network", "this_computer", "localhost"),
        ("CHAOSCYPHER_SECURITY__NETWORK_ACCESS", "this_computer", "home_network", "localhost"),
        ("CHAOSCYPHER_ALLOWED_HOSTS", "localhost,127.0.0.1", "home_network", "nas.lan"),
        # Any other value than a map switches the saved names off, but not the answer.
        ("CHAOSCYPHER_SECURITY", "x", "home_network", "nas.lan"),
        ("CHAOSCYPHER_SECURITY", '{network_access="home_network"}', "this_computer", "localhost"),
    ],
)
def test_an_answer_the_environment_overrules_makes_no_account(
    house: Callable[[Surroundings], _House],
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str,
    answer: str,
    host: str,
) -> None:
    monkeypatch.setenv(variable, value)
    reload_settings()
    home = house(BARE)
    body = {**BODY, "network_access": answer, "setup_code": home.code}
    refused = home.device("127.0.0.1", host).post(SETUP, json=body)
    assert refused.status_code == 409
    assert refused.json()["error"] == "SET_BY_ENVIRONMENT"
    assert variable in refused.json()["message"]
    assert not home.gate._has_account()
    # Nothing stays behind for the day the variable is gone.
    monkeypatch.delenv(variable)
    reload_settings()
    assert _access() is NetworkAccess.UNANSWERED
    assert get_settings().security.allowed_hosts == ["localhost", "127.0.0.1", "::1"]


@pytest.mark.parametrize("answer", ["this_computer", "home_network"])
@pytest.mark.parametrize(
    "section",
    [
        "x",
        '{network_access="unanswered"}',
        "{allow_external_access=false}",
        '{allowed_hosts=["localhost"]}',
    ],
)
def test_a_section_from_the_environment_that_leaves_the_answer_alone_is_no_hindrance(
    house: Callable[[Surroundings], _House],
    monkeypatch: pytest.MonkeyPatch,
    section: str,
    answer: str,
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_SECURITY", section)
    reload_settings()
    here = house(BARE).device("127.0.0.1")
    assert here.post(SETUP, json={**BODY, "network_access": answer}).status_code == 201
    reload_settings()
    assert _access() == answer


def test_a_setup_without_a_host_header_blames_no_variable(
    house: Callable[[Surroundings], _House],
) -> None:
    home = house(BARE)
    body = {**BODY, "network_access": "home_network", "setup_code": home.code}
    sent = home.device("127.0.0.1").post(SETUP, json=body, headers={"Host": ""})
    assert sent.status_code == 400
    assert sent.json()["error"] == "HOST_HEADER_MISSING"
    assert not home.gate._has_account()


def test_an_answer_that_agrees_with_the_environment_is_taken(
    house: Callable[[Surroundings], _House], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_SECURITY__NETWORK_ACCESS", "home_network")
    monkeypatch.setenv("CHAOSCYPHER_ALLOWED_HOSTS", "localhost,nas.lan")
    reload_settings()
    home = house(BARE)
    laptop = home.device(LAN, "nas.lan")
    body = {**BODY, "network_access": "home_network", "setup_code": home.code}
    assert laptop.post(SETUP, json=body).status_code == 201
    assert laptop.get(STATUS).json()["authenticated"] is True


def test_two_server_processes_make_one_account_with_its_own_answer(
    house: Callable[[Surroundings], _House],
) -> None:
    """Two apps on one data directory stand for two processes: neither knows the other's lock."""
    homes = [house(BARE), house(BARE)]
    answers = ["this_computer", "home_network"]

    def set_up(index: int) -> int:
        body = {**BODY, "username": f"owner-{index}", "network_access": answers[index]}
        return homes[index].device("127.0.0.1").post(SETUP, json=body).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(set_up, [0, 1]))
    assert sorted(codes) == [201, 409]
    assert _access() == answers[codes.index(201)]


def test_an_account_somebody_else_made_never_stays_without_an_answer(
    house: Callable[[Surroundings], _House], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = house(BARE)
    credentials = CredentialsFile(get_settings().local_auth.credentials_path)
    save = home.gate._save

    def save_and_lose(updates: dict[str, Any]) -> None:
        save(updates)
        if not credentials.is_initialized():
            credentials.initialize("other", "a-Password-2")

    monkeypatch.setattr(home.gate, "_save", save_and_lose)
    here = home.device("127.0.0.1")
    assert here.post(SETUP, json={**BODY, "network_access": "home_network"}).status_code == 409
    assert _access() is NetworkAccess.THIS_COMPUTER


# --- changing the answer later -----------------------------------------------------------------


def _signed_in_laptop(home: _House) -> TestClient:
    laptop = home.device(LAN, "nas.lan")
    body = {**BODY, "network_access": "home_network", "setup_code": home.code}
    assert laptop.post(SETUP, json=body).status_code == 201
    laptop.headers["X-Auth-User"] = "admin"
    laptop.headers["X-Auth-Edge-Token"] = "edge"
    laptop.headers["X-Real-IP"] = LAN
    return laptop


@pytest.mark.parametrize(
    "change", [{"network_access": "this_computer"}, {"allowed_hosts": ["localhost"]}]
)
def test_a_change_that_locks_its_sender_out_has_to_be_meant(
    house: Callable[[Surroundings], _House],
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
) -> None:
    monkeypatch.setenv("CHAOSCYPHER_EDGE_AUTH_TOKEN", "edge")
    reload_settings()
    monkeypatch.setattr("chaoscypher_cortex.features.settings.api.read_surroundings", lambda: BARE)
    laptop = _signed_in_laptop(house(BARE))
    told = laptop.patch(SETTINGS, json={"security": change})
    assert told.status_code == 409
    assert told.json()["error"] == "WOULD_LOSE_ACCESS"
    assert laptop.get(STATUS).status_code == 200
    # Other settings, and names that keep this device in, need no word.
    assert laptop.patch(SETTINGS, json={"dark_mode": False}).status_code == 200
    names = {"allowed_hosts": ["localhost", "nas.lan", "other.lan"]}
    assert laptop.patch(SETTINGS, json={"security": names}).status_code == 200
    meant = laptop.patch(f"{SETTINGS}?accept_losing_access=true", json={"security": change})
    assert meant.status_code == 200
    assert laptop.get(STATUS).status_code in {403, 421}


def test_nothing_goes_back_to_no_answer(
    house: Callable[[Surroundings], _House], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without an answer an installation whose wizard was not finished lets everybody in."""
    monkeypatch.setenv("CHAOSCYPHER_EDGE_AUTH_TOKEN", "edge")
    reload_settings()
    monkeypatch.setattr("chaoscypher_cortex.features.settings.api.read_surroundings", lambda: BARE)
    home = house(BARE)
    laptop = _signed_in_laptop(home)
    back = laptop.patch(SETTINGS, json={"security": {"network_access": "unanswered"}})
    assert back.status_code == 400
    assert "answered already" in back.json()["message"]
    assert laptop.post(f"{SETTINGS}/reset").status_code == 200
    reload_settings()
    assert _access() is NetworkAccess.HOME_NETWORK
    assert laptop.get(STATUS).status_code == 200
    assert home.device(LAN, "rebound.example").get(STATUS).status_code == 421


def test_the_answer_is_part_of_the_request_and_a_refusal_repeats_no_secret(
    house: Callable[[Surroundings], _House],
) -> None:
    home = house(BARE)
    body = {**BODY, "setup_code": "typed-code-1234"}
    del body["network_access"]
    refused = home.device("127.0.0.1").post(SETUP, json=body)
    assert refused.status_code == 422
    assert "network_access" in refused.text
    assert BODY["password"] not in refused.text
    assert "typed-code-1234" not in refused.text


def test_the_refusal_comes_before_every_other_middleware(
    house: Callable[[Surroundings], _House],
) -> None:
    """A preflight or a flood from a refused device reaches neither CORS nor the rate limiter."""
    home = house(BARE)
    assert home.device("127.0.0.1").post(SETUP, json=BODY).status_code == 201
    names = [middleware.cls.__name__ for middleware in home.app.user_middleware]
    assert names.index("NetworkAccessMiddleware") <= 1  # only the adapter cleanup is outside it
    preflight = home.device(LAN).options(
        STATUS,
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
    )
    assert preflight.status_code == 403
    assert "access-control-allow-origin" not in preflight.headers


# --- an installation from before the question --------------------------------------------------


def test_an_upgrade_changes_nothing(house: Callable[[Surroundings], _House]) -> None:
    home = house(UNSTATED)
    CredentialsFile(get_settings().local_auth.credentials_path).initialize("admin", "a-Password-1")
    get_config_manager().update_settings({"setup_completed": True})
    home.gate.at_start()
    assert home.shown == []
    assert _access() is NetworkAccess.UNANSWERED
    assert home.device(LAN).get(STATUS).status_code == 200
    assert home.device(LAN, "192.168.1.5").get(STATUS).status_code == 421
    get_config_manager().update_settings({"security": {"allow_external_access": True}})
    assert home.device(LAN, "192.168.1.5").get(STATUS).status_code == 200
