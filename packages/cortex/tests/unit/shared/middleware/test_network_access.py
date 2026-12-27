# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The network-access check: the Host header first, then where the caller is."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect

from chaoscypher_core.app_config import SecuritySettings, Settings
from chaoscypher_core.utils.network_access import NetworkAccess, PublishedOn, Surroundings
from chaoscypher_cortex.shared.middleware.network_access import NetworkAccessMiddleware


LAN = "192.168.1.77"
EDGE_TOKEN = "made-up-edge-token"  # gitleaks:allow (made up)
BARE = Surroundings(container=False)
CONTAINER = Surroundings(
    container=True,
    published_on=PublishedOn.THIS_COMPUTER,
    indistinct=frozenset({"172.17.0.1"}),
)


def _app(provider: Callable[[], Settings], place: Surroundings = BARE) -> FastAPI:
    app = FastAPI()
    app.add_middleware(
        NetworkAccessMiddleware, settings_provider=provider, place_provider=lambda: place
    )

    @app.get("/stream")
    def stream() -> StreamingResponse:
        return StreamingResponse(iter(["data: 1\n\n"]), media_type="text/event-stream")

    @app.get("/api/v1/auth/verify")
    def verify() -> dict:
        return {"asked": True}

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text("in")
        await socket.close()

    inner = FastAPI()

    @inner.get("/")
    def mounted() -> dict:
        return {"mounted": True}

    app.mount("/mcp", inner)

    @app.get("/ok")
    def ok() -> dict:
        return {"ok": True}

    return app


def _static(security: SecuritySettings, *, setup_completed: bool = True) -> Callable[[], Settings]:
    """Build a constant Settings provider for tests.

    Defaults to ``setup_completed=True`` so the existing test bodies exercise
    the post-setup policy paths. Tests targeting the pre-setup bypass pass
    ``setup_completed=False`` explicitly.
    """
    return lambda: Settings(security=security, setup_completed=setup_completed)


def test_accepts_allowed_host() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["localhost"]))))
    r = client.get("/ok", headers={"Host": "localhost"})
    assert r.status_code == 200


def test_accepts_allowed_host_with_port() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["localhost"]))))
    r = client.get("/ok", headers={"Host": "localhost:8080"})
    assert r.status_code == 200


def test_accepts_ipv6_loopback() -> None:
    sec = SecuritySettings(allowed_hosts=["localhost", "127.0.0.1", "::1"])
    client = TestClient(_app(_static(sec)))
    r = client.get("/ok", headers={"Host": "[::1]:8080"})
    assert r.status_code == 200


def test_rejects_other_host_returns_421_json_by_default() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["localhost"]))))
    r = client.get("/ok", headers={"Host": "evil.example"})
    assert r.status_code == 421
    body = r.json()
    assert body["error"] == "host_not_allowed"
    assert "evil.example" in body["message"]
    assert body["details"]["attempted_host"] == "evil.example"


def test_rejects_other_host_returns_html_for_browser() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["localhost"]))))
    r = client.get(
        "/ok",
        headers={"Host": "evil.example", "Accept": "text/html,application/xhtml+xml"},
    )
    assert r.status_code == 421
    assert r.headers["content-type"].startswith("text/html")
    assert "Chaos Cypher" in r.text
    assert "evil.example" in r.text


def test_rejects_localhost_subdomain_attack() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["localhost"]))))
    r = client.get("/ok", headers={"Host": "localhost.evil.com"})
    assert r.status_code == 421


def test_case_insensitive_match() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["localhost"]))))
    r = client.get("/ok", headers={"Host": "LOCALHOST:8080"})
    assert r.status_code == 200


def test_wildcard_allows_all() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["*"]))))
    r = client.get("/ok", headers={"Host": "anything.example.com"})
    assert r.status_code == 200


def test_allow_external_access_bypasses_check() -> None:
    sec = SecuritySettings(allowed_hosts=["localhost"], allow_external_access=True)
    client = TestClient(_app(_static(sec)))
    r = client.get("/ok", headers={"Host": "anything.example.com"})
    assert r.status_code == 200


def test_empty_host_header_rejected() -> None:
    client = TestClient(_app(_static(SecuritySettings(allowed_hosts=["localhost"]))))
    r = client.get("/ok", headers={"Host": ""})
    assert r.status_code == 421


def test_settings_provider_is_called_per_request() -> None:
    state = {
        "settings": Settings(
            security=SecuritySettings(allowed_hosts=["localhost"]),
            setup_completed=True,
        )
    }

    def provider() -> Settings:
        return state["settings"]

    client = TestClient(_app(provider))

    r1 = client.get("/ok", headers={"Host": "lan.local"})
    assert r1.status_code == 421

    state["settings"] = Settings(
        security=SecuritySettings(allowed_hosts=["localhost"], allow_external_access=True),
        setup_completed=True,
    )

    r2 = client.get("/ok", headers={"Host": "lan.local"})
    assert r2.status_code == 200


def test_pre_setup_bypasses_host_check() -> None:
    """Pre-setup (setup_completed=False) accepts any Host header so the
    operator can reach /setup from any device on their LAN to complete
    first-run setup.
    """
    sec = SecuritySettings(allowed_hosts=["localhost"])
    client = TestClient(_app(_static(sec, setup_completed=False)))

    # Non-loopback Host that would normally be rejected
    r = client.get("/ok", headers={"Host": "192.168.1.20"})
    assert r.status_code == 200

    # Empty Host header (would also normally be rejected)
    r_empty = client.get("/ok", headers={"Host": ""})
    assert r_empty.status_code == 200


def test_post_setup_resumes_host_check() -> None:
    """Flipping setup_completed True restores the normal allow-list check."""
    sec = SecuritySettings(allowed_hosts=["localhost"])
    state = {
        "settings": Settings(security=sec, setup_completed=False),
    }

    def provider() -> Settings:
        return state["settings"]

    client = TestClient(_app(provider))

    # Pre-setup: any host allowed
    r1 = client.get("/ok", headers={"Host": "192.168.1.20"})
    assert r1.status_code == 200

    # Flip to post-setup
    state["settings"] = Settings(security=sec, setup_completed=True)

    # Now the same host is rejected
    r2 = client.get("/ok", headers={"Host": "192.168.1.20"})
    assert r2.status_code == 421


# --- the caller, with an answer from setup ---------------------------------------------------


def _answered(
    access: NetworkAccess, monkeypatch: pytest.MonkeyPatch, *, setup_completed: bool = True
) -> Callable[[], Settings]:
    monkeypatch.setenv("CHAOSCYPHER_AUTH_EDGE_TOKEN", EDGE_TOKEN)
    settings = Settings(
        security=SecuritySettings(network_access=access), setup_completed=setup_completed
    )
    settings.local_auth.edge_auth_token = SecretStr(EDGE_TOKEN)
    return lambda: settings


def _get(app: FastAPI, address: str, path: str = "/ok", host: str = "localhost", **headers: str):
    client = TestClient(app, client=(address, 50000))
    return client.get(path, headers={"Host": host, **headers})


def _by_nginx(caller: str, **headers: str) -> dict[str, str]:
    """What our nginx sends on: its token and the address it saw itself."""
    return {
        "X-Auth-Edge-Token": EDGE_TOKEN,
        "X-Real-IP": caller,
        "X-Forwarded-For": caller,
        "X-Forwarded-Proto": "http",
        **headers,
    }


@pytest.mark.parametrize("path", ["/ok", "/stream", "/mcp/", "/not-there"])
@pytest.mark.parametrize("setup_completed", [True, False])
def test_only_this_computer_refuses_another_device_everywhere(
    path: str, setup_completed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also between the account and the wizard's end: the answer counts from the account on."""
    provider = _answered(NetworkAccess.THIS_COMPUTER, monkeypatch, setup_completed=setup_completed)
    refused = _get(_app(provider), LAN, path)
    assert refused.status_code == 403
    assert refused.json()["error"] == "other_computer_not_allowed"
    assert _get(_app(provider), "127.0.0.1", path).status_code in {200, 404}


def test_the_refusal_is_a_page_for_a_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(_answered(NetworkAccess.THIS_COMPUTER, monkeypatch))
    page = _get(app, LAN, Accept="text/html")
    assert page.status_code == 403
    assert page.headers["content-type"].startswith("text/html")
    assert "cc-cortex network-access home-network" in page.text


@pytest.mark.parametrize("header", ["X-Forwarded-For", "X-Real-IP", "Forwarded", "Via"])
def test_a_header_does_not_make_a_device_this_computer(
    header: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(_answered(NetworkAccess.THIS_COMPUTER, monkeypatch))
    assert _get(app, LAN, **{header: "127.0.0.1"}).status_code == 403
    # A proxy on this computer passes on people from elsewhere.
    assert _get(app, "127.0.0.1", **{header: "127.0.0.1"}).status_code == 403


def test_a_wrong_edge_token_buys_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(_answered(NetworkAccess.THIS_COMPUTER, monkeypatch))
    headers = _by_nginx("127.0.0.1") | {"X-Auth-Edge-Token": "guess"}
    assert _get(app, LAN, **headers).status_code == 403


def test_through_our_nginx_the_address_it_saw_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(_answered(NetworkAccess.THIS_COMPUTER, monkeypatch), CONTAINER)
    assert _get(app, "127.0.0.1", **_by_nginx("172.17.0.1")).status_code == 200
    assert _get(app, "127.0.0.1", **_by_nginx(LAN)).status_code == 403
    chain = _by_nginx("172.17.0.1") | {"X-Forwarded-For": "127.0.0.1, 172.17.0.1"}
    assert _get(app, "127.0.0.1", **chain).status_code == 403


def test_a_second_value_of_a_header_does_not_hide(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(_answered(NetworkAccess.THIS_COMPUTER, monkeypatch), CONTAINER)
    client = TestClient(app, client=("127.0.0.1", 50000))
    nginx = [("Host", "localhost"), *_by_nginx("172.17.0.1").items()]
    assert client.get("/ok", headers=nginx).status_code == 200
    assert client.get("/ok", headers=[*nginx, ("X-Forwarded-For", LAN)]).status_code == 403


def test_nginxs_own_question_is_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refusal here would come out of nginx as a 500; the request itself is judged after it."""
    app = _app(_answered(NetworkAccess.THIS_COMPUTER, monkeypatch), CONTAINER)
    path = "/api/v1/auth/verify"
    assert _get(app, "127.0.0.1", path, **_by_nginx(LAN)).status_code == 200
    assert _get(app, LAN, path).status_code == 403


def test_a_websocket_is_refused_the_same_way(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(_answered(NetworkAccess.THIS_COMPUTER, monkeypatch))
    here = TestClient(app, client=("127.0.0.1", 1))
    with here.websocket_connect("/ws", headers={"host": "localhost"}) as socket:
        assert socket.receive_text() == "in"
    elsewhere = TestClient(app, client=(LAN, 1))
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        elsewhere.websocket_connect("/ws", headers={"host": "localhost"}),
    ):
        pass
    assert closed.value.code == 1008


def test_the_home_network_answer_serves_it_and_stays_closed_to_rebinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(_answered(NetworkAccess.HOME_NETWORK, monkeypatch))
    assert _get(app, LAN, host="192.168.1.5:8080").status_code == 200
    assert _get(app, LAN, host="rebound.example").status_code == 421
    assert _get(app, "127.0.0.1").status_code == 200
