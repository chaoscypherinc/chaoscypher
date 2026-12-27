# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Integration tests for /api/v1/auth routes."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from chaoscypher_core.services.local_auth import (
    CredentialsFile,
    generate_api_key,
    hash_api_key,
)
from chaoscypher_cortex.features.local_auth import service as service_module
from chaoscypher_cortex.features.local_auth.api import build_router
from chaoscypher_cortex.features.local_auth.bearer_throttle import BEARER_FAILURE_LIMIT
from chaoscypher_cortex.features.local_auth.service import LocalAuthService
from chaoscypher_cortex.features.local_auth.setup_gate import SetupGate  # noqa: TC001


@pytest.fixture
def app(tmp_path: Path, open_gate: SetupGate) -> FastAPI:
    """FastAPI app wired with a fresh LocalAuthService per test."""
    fastapi_app = FastAPI()
    service = LocalAuthService(
        credentials=CredentialsFile(tmp_path / "creds.json"),
        session_secret=b"y" * 32,
        cookie_ttl_seconds=60,
    )
    fastapi_app.include_router(
        build_router(
            service,
            cookie_name="cc_session",
            cookie_secure_provider=lambda: False,
            setup_gate=open_gate,
        )
    )
    return fastapi_app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """Bound TestClient for the fixture app."""
    return TestClient(app)


def test_status_before_setup(client: TestClient) -> None:
    """Before first-run setup, status reports setup_needed=True."""
    r = client.get("/api/v1/auth/status")
    assert r.status_code == 200
    assert r.json() == {
        "setup_needed": True,
        "authenticated": False,
        "username": None,
        "setup_code_needed": False,
    }


def test_setup_rejects_password_under_8_chars(client: TestClient) -> None:
    """Passwords under 8 chars must be rejected (422 validation error)."""
    r = client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "Short1",
            "network_access": "this_computer",
        },  # 6 chars
    )
    assert r.status_code == 422


def test_setup_creates_session(client: TestClient) -> None:
    """POST /setup returns 201 and sets the session cookie."""
    r = client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    assert r.status_code == 201
    assert "cc_session" in r.cookies


def test_setup_twice_409(client: TestClient) -> None:
    """Second /setup call must return 409 Conflict."""
    first = client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    assert first.status_code == 201
    r = client.post(
        "/api/v1/auth/setup",
        json={
            "username": "second",
            "password": "PasswordPassword2",
            "network_access": "this_computer",
        },
    )
    assert r.status_code == 409


def test_login_happy_path(client: TestClient) -> None:
    """POST /login with correct credentials issues a session cookie."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    client.cookies.clear()
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "PasswordPassword1"},
    )
    assert r.status_code == 200
    assert "cc_session" in r.cookies


def test_login_wrong_password_401(client: TestClient) -> None:
    """Wrong password must return 401."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    client.cookies.clear()
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "WrongPassword1234"},
    )
    assert r.status_code == 401


def test_login_wrong_username_401(client: TestClient) -> None:
    """Wrong username must return 401."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    client.cookies.clear()
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "nope", "password": "PasswordPassword1"},
    )
    assert r.status_code == 401


def test_login_before_setup_409(client: TestClient) -> None:
    """Login before setup must return 409."""
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "PasswordPassword1"},
    )
    assert r.status_code == 409


def test_verify_200_with_valid_cookie(client: TestClient) -> None:
    """/verify returns 200 + X-Auth-User header with a valid cookie."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    r = client.get("/api/v1/auth/verify")
    assert r.status_code == 200
    assert r.headers.get("X-Auth-User") == "admin"


def test_verify_401_without_cookie(client: TestClient) -> None:
    """/verify returns 401 for unauthenticated callers."""
    r = client.get("/api/v1/auth/verify")
    assert r.status_code == 401


def test_verify_with_api_key(client: TestClient) -> None:
    """/verify accepts a valid Authorization: Bearer <api-key> header."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    r = client.post("/api/v1/auth/keys", json={"name": "CLI"})
    key = r.json()["key"]
    client.cookies.clear()
    r = client.get("/api/v1/auth/verify", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200
    assert r.headers.get("X-Auth-User") == "admin"


def test_verify_with_bad_api_key_401(client: TestClient) -> None:
    """/verify rejects an invalid bearer token."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    client.cookies.clear()
    r = client.get(
        "/api/v1/auth/verify",
        headers={"Authorization": "Bearer cc_live_definitely_wrong"},
    )
    assert r.status_code == 401


def test_logout_clears_cookie(client: TestClient) -> None:
    """POST /logout returns 204 and subsequent /verify fails."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    r = client.post("/api/v1/auth/logout")
    assert r.status_code == 204
    r = client.get("/api/v1/auth/verify")
    assert r.status_code == 401


def test_me_returns_username(client: TestClient) -> None:
    """GET /me returns the authenticated username."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    r = client.get("/api/v1/auth/me")
    assert r.status_code == 200
    assert r.json() == {"username": "admin"}


def test_me_401_without_auth(client: TestClient) -> None:
    """GET /me without auth returns 401."""
    r = client.get("/api/v1/auth/me")
    assert r.status_code == 401


def test_create_and_list_keys(client: TestClient) -> None:
    """Create two API keys and list them without exposing secret material."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    client.post("/api/v1/auth/keys", json={"name": "one"})
    client.post("/api/v1/auth/keys", json={"name": "two"})
    r = client.get("/api/v1/auth/keys")
    assert r.status_code == 200
    names = {k["name"] for k in r.json()}
    assert names == {"one", "two"}
    for item in r.json():
        assert "key" not in item
        assert "hash" not in item


def test_revoke_key(client: TestClient) -> None:
    """Revoked keys immediately stop authenticating."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    create = client.post("/api/v1/auth/keys", json={"name": "tmp"})
    key_id = create.json()["id"]
    plaintext = create.json()["key"]
    r = client.delete(f"/api/v1/auth/keys/{key_id}")
    assert r.status_code == 204
    client.cookies.clear()
    r = client.get("/api/v1/auth/verify", headers={"Authorization": f"Bearer {plaintext}"})
    assert r.status_code == 401


def test_revoke_unknown_key_404(client: TestClient) -> None:
    """Revoking an unknown key id returns 404."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    r = client.delete("/api/v1/auth/keys/k_doesnotexist")
    assert r.status_code == 404


def test_password_change_invalidates_old_session(client: TestClient) -> None:
    """Password change bumps session epoch, invalidating outstanding cookies."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "OldPassword123456",
            "network_access": "this_computer",
        },
    )
    r = client.post(
        "/api/v1/auth/password",
        json={"old_password": "OldPassword123456", "new_password": "NewPassword123456"},
    )
    assert r.status_code == 204
    # The endpoint cleared the cookie; but also the epoch bumped, so even the
    # preserved cookie in the jar wouldn't verify. Confirm via /verify.
    r = client.get("/api/v1/auth/verify")
    assert r.status_code == 401


def test_password_change_wrong_old_403(client: TestClient) -> None:
    """Supplying the wrong old password returns 403."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "OldPassword123456",
            "network_access": "this_computer",
        },
    )
    r = client.post(
        "/api/v1/auth/password",
        json={"old_password": "WrongPassword12345", "new_password": "NewPassword123456"},
    )
    assert r.status_code == 403


def test_username_change_issues_new_cookie(client: TestClient) -> None:
    """Renaming the admin account issues a fresh cookie bound to new name."""
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    r = client.post(
        "/api/v1/auth/username",
        json={"password": "PasswordPassword1", "new_username": "newname"},
    )
    assert r.status_code == 200
    assert r.json() == {"username": "newname"}
    # New cookie should have been set on the response; /me reflects the new name.
    r = client.get("/api/v1/auth/me")
    assert r.json() == {"username": "newname"}


def test_cookie_secure_provider_resolved_per_request(tmp_path: Path, open_gate: SetupGate) -> None:
    """Flipping the provider's return flips the Secure cookie attribute.

    The router must call the provider on every cookie write instead of
    freezing the boolean at construction, so enabling TLS at runtime
    upgrades cookies without an app rebuild.
    """
    fastapi_app = FastAPI()
    service = LocalAuthService(
        credentials=CredentialsFile(tmp_path / "creds.json"),
        session_secret=b"y" * 32,
        cookie_ttl_seconds=60,
    )
    secure_flag = {"value": False}
    fastapi_app.include_router(
        build_router(
            service,
            cookie_name="cc_session",
            cookie_secure_provider=lambda: secure_flag["value"],
            setup_gate=open_gate,
        )
    )
    client = TestClient(fastapi_app)

    r = client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    assert r.status_code == 201
    assert "secure" not in r.headers["set-cookie"].lower()

    # Simulate TLS being enabled at runtime — same router, no rebuild.
    secure_flag["value"] = True
    client.cookies.clear()
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "PasswordPassword1"},
    )
    assert r.status_code == 200
    assert "secure" in r.headers["set-cookie"].lower()


def _session_cookie_attrs(set_cookie: str) -> dict[str, str]:
    """Parse a Set-Cookie header into lower-cased attribute -> value.

    Parsed per attribute, not substring-matched: ``"strict"`` must be the
    SameSite value, not text found anywhere in the header.
    """
    attrs: dict[str, str] = {}
    for part in set_cookie.split(";")[1:]:
        name, _, value = part.strip().partition("=")
        attrs[name.lower()] = value.lower()
    return attrs


def test_session_cookie_is_httponly_and_samesite_strict(client: TestClient) -> None:
    """Setup, login and logout all send HttpOnly + SameSite=Strict on path /.

    SameSite=Strict is the app's only CSRF defence for cookie-authenticated
    writes and HttpOnly keeps an XSS from reading the session; the logout
    clear must mirror both or browsers ignore the deletion.
    """
    creds = {"username": "admin", "password": "PasswordPassword1"}
    r = client.post("/api/v1/auth/setup", json={**creds, "network_access": "this_computer"})
    assert r.status_code == 201
    headers = [r.headers["set-cookie"]]
    client.cookies.clear()
    r = client.post("/api/v1/auth/login", json=creds)
    assert r.status_code == 200
    headers.append(r.headers["set-cookie"])
    r = client.post("/api/v1/auth/logout")
    assert r.status_code < 300
    headers.append(r.headers["set-cookie"])

    for header in headers:
        assert header.startswith("cc_session=")
        attrs = _session_cookie_attrs(header)
        assert "httponly" in attrs, header
        assert attrs.get("samesite") == "strict", header
        assert attrs.get("path") == "/", header


def test_logout_invalidates_existing_session_cookie(app: FastAPI) -> None:
    """After /logout, the previously-issued cookie is no longer accepted.

    TestClient follows redirects and merges cookies automatically, so we must
    use follow_redirects=False and manually reattach the saved cookie value to
    confirm the server-side epoch bump rejects it.
    """
    client = TestClient(app, follow_redirects=False)

    # Bootstrap: setup creates a session cookie.
    client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )

    # Capture the raw cookie value while it still works.
    old_cookie_value = client.cookies.get("cc_session")
    assert old_cookie_value is not None, "Setup should have issued a session cookie"

    # Confirm the cookie authenticates successfully before logout.
    me_before = client.get("/api/v1/auth/me")
    assert me_before.status_code == 200

    # Logout — this should bump the session epoch server-side.
    logout_resp = client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 204

    # Re-attach the OLD cookie value (the client jar was cleared by logout's
    # delete_cookie response, so we set it explicitly).
    client.cookies.set("cc_session", old_cookie_value)

    # The old cookie must now be rejected because the epoch advanced.
    me_after = client.get("/api/v1/auth/me")
    assert me_after.status_code == 401


@pytest.mark.parametrize(
    "headers",
    [{}, {"Cookie": "cc_session=forged"}, {"Authorization": "Bearer nope"}],
    ids=["nobody", "forged-cookie", "wrong-key"],
)
def test_a_strangers_logout_signs_nobody_else_out(app: FastAPI, headers: dict[str, str]) -> None:
    """Anyone on the network could keep the person signed out by calling it in a loop."""
    person = TestClient(app)
    person.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )

    r = TestClient(app).post("/api/v1/auth/logout", headers=headers)

    assert r.status_code == 204
    assert r.headers["set-cookie"].startswith('cc_session="";')  # their own cookie still goes
    assert person.get("/api/v1/auth/me").status_code == 200


def test_an_old_cookies_logout_does_not_end_the_newer_sessions(app: FastAPI) -> None:
    creds = {"username": "admin", "password": "PasswordPassword1"}
    old = TestClient(app)
    old.post("/api/v1/auth/setup", json={**creds, "network_access": "this_computer"})
    stale = old.cookies.get("cc_session")
    old.post("/api/v1/auth/logout")
    person = TestClient(app)
    person.post("/api/v1/auth/login", json=creds)

    old.cookies.set("cc_session", stale)
    assert old.post("/api/v1/auth/logout").status_code == 204

    assert person.get("/api/v1/auth/me").status_code == 200


# ---------------------------------------------------------------------------
# Bearer failure throttle (bcrypt CPU-exhaustion fix)
# ---------------------------------------------------------------------------


_EDGE_TOKEN = "edge-secret"


@pytest.fixture
def edge_client(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """TestClient whose requests arrive edge-verified, so X-Real-IP is trusted.

    Mirrors the real subrequest: nginx sets ``X-Real-IP`` from ``$remote_addr``
    and forwards the edge token, which is what lets ``client_ip`` key the
    throttle per client rather than collapsing every caller into the nginx
    loopback peer.
    """
    from chaoscypher_core import app_config
    from chaoscypher_core.app_config import LocalAuthSettings, Settings

    settings = Settings(
        dev_mode=False,
        local_auth=LocalAuthSettings(edge_auth_token=SecretStr(_EDGE_TOKEN)),
    )
    monkeypatch.setattr(app_config, "get_settings", lambda: settings)
    client = TestClient(app)
    client.headers.update({"X-Auth-Edge-Token": _EDGE_TOKEN})
    return client


def _bad_bearer(client: TestClient, ip: str) -> int:
    return client.get(
        "/api/v1/auth/verify",
        headers={"Authorization": "Bearer cc_live_definitely_wrong", "X-Real-IP": ip},
    ).status_code


def test_bearer_throttle_short_circuits_after_five_failures(
    edge_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 6th bad bearer from one client is refused without a key lookup."""
    edge_client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    edge_client.cookies.clear()

    lookups = {"n": 0}
    real = service_module.resolve_api_key

    def _counting(key: str, store: object) -> str | None:
        lookups["n"] += 1
        return real(key, store)  # type: ignore[arg-type,no-any-return]

    monkeypatch.setattr(service_module, "resolve_api_key", _counting)

    for _ in range(BEARER_FAILURE_LIMIT):
        assert _bad_bearer(edge_client, "203.0.113.7") == 401
    assert lookups["n"] == BEARER_FAILURE_LIMIT

    assert _bad_bearer(edge_client, "203.0.113.7") == 401
    assert lookups["n"] == BEARER_FAILURE_LIMIT, "blocked attempt must not reach the key lookup"


def test_bearer_throttle_is_per_client(edge_client: TestClient) -> None:
    """Blocking one address must not block another."""
    edge_client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    key = edge_client.post("/api/v1/auth/keys", json={"name": "CLI"}).json()["key"]
    edge_client.cookies.clear()

    for _ in range(BEARER_FAILURE_LIMIT + 1):
        assert _bad_bearer(edge_client, "203.0.113.7") == 401

    r = edge_client.get(
        "/api/v1/auth/verify",
        headers={"Authorization": f"Bearer {key}", "X-Real-IP": "203.0.113.8"},
    )
    assert r.status_code == 200


def test_bearer_throttle_never_affects_the_cookie_path(edge_client: TestClient) -> None:
    """A blocked bearer client can still authenticate with a session cookie."""
    edge_client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    cookie = edge_client.cookies.get("cc_session")
    assert cookie is not None
    edge_client.cookies.clear()

    for _ in range(BEARER_FAILURE_LIMIT + 1):
        assert _bad_bearer(edge_client, "203.0.113.7") == 401

    edge_client.cookies.set("cc_session", cookie)
    r = edge_client.get("/api/v1/auth/verify", headers={"X-Real-IP": "203.0.113.7"})
    assert r.status_code == 200
    assert r.headers.get("X-Auth-User") == "admin"


def test_valid_key_still_works_below_the_limit(edge_client: TestClient) -> None:
    """Four failures then a good key: the good key must be accepted."""
    edge_client.post(
        "/api/v1/auth/setup",
        json={
            "username": "admin",
            "password": "PasswordPassword1",
            "network_access": "this_computer",
        },
    )
    key = edge_client.post("/api/v1/auth/keys", json={"name": "CLI"}).json()["key"]
    edge_client.cookies.clear()

    for _ in range(BEARER_FAILURE_LIMIT - 1):
        assert _bad_bearer(edge_client, "203.0.113.7") == 401

    r = edge_client.get(
        "/api/v1/auth/verify",
        headers={"Authorization": f"Bearer {key}", "X-Real-IP": "203.0.113.7"},
    )
    assert r.status_code == 200


# The worst case this design admits: every thread already running when the
# Nth failure latches the block has passed its re-check, so it still does its
# one bcrypt pass. That is BEARER_FAILURE_LIMIT completions plus at most
# (executor workers - 1) already in flight. ``asyncio.to_thread`` dispatches
# to the event loop's default executor (not anyio's limiter), so the test
# pins that executor and the bound becomes a number rather than a race.
_TEST_THREAD_CAPACITY = 4
_CONCURRENT_ATTEMPTS = 30


@pytest.mark.asyncio
async def test_concurrent_bad_bearers_from_one_client_are_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, open_gate: SetupGate
) -> None:
    """Concurrent wrong bearers must not each get a full bcrypt pass.

    The guard used to be evaluated only on arrival, before the verify was
    handed to a worker thread, and the failure was recorded only after that
    thread returned — so every request that arrived before the fifth failure
    *completed* sailed past the guard. 30 concurrent attempts from one
    address bought 30 bcrypt scans; the throttle capped nothing.
    """
    from concurrent.futures import ThreadPoolExecutor

    from chaoscypher_core import app_config
    from chaoscypher_core.app_config import LocalAuthSettings, Settings
    from chaoscypher_core.services.local_auth import api_key_lookup

    settings = Settings(
        dev_mode=False,
        local_auth=LocalAuthSettings(edge_auth_token=SecretStr(_EDGE_TOKEN)),
    )
    monkeypatch.setattr(app_config, "get_settings", lambda: settings)

    # Bootstrap an install with one *legacy* (selector-less) key, so the
    # migration loop is non-empty and a wrong key really does reach bcrypt.
    creds = CredentialsFile(tmp_path / "creds.json")
    creds.initialize("admin", "PasswordPassword1")
    creds.add_api_key("old", hash_api_key(generate_api_key()))
    service = LocalAuthService(credentials=creds, session_secret=b"y" * 32, cookie_ttl_seconds=60)
    app = FastAPI()
    app.include_router(
        build_router(
            service,
            cookie_name="cc_session",
            cookie_secure_provider=lambda: False,
            setup_gate=open_gate,
        )
    )

    calls = {"bcrypt": 0}
    lock = threading.Lock()

    def _counting_verify(key: str, hashed: str) -> bool:
        with lock:
            calls["bcrypt"] += 1
        time.sleep(0.02)  # widen the window the old code left open
        return False

    monkeypatch.setattr(api_key_lookup, "verify_api_key", _counting_verify)

    executor = ThreadPoolExecutor(max_workers=_TEST_THREAD_CAPACITY)
    asyncio.get_running_loop().set_default_executor(executor)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://edge") as client:
        headers = {
            "Authorization": "Bearer cc_live_definitely_wrong",
            "X-Real-IP": "203.0.113.9",
            "X-Auth-Edge-Token": _EDGE_TOKEN,
        }
        results = await asyncio.gather(
            *(
                client.get("/api/v1/auth/verify", headers=headers)
                for _ in range(_CONCURRENT_ATTEMPTS)
            )
        )

    executor.shutdown(wait=True)

    assert all(r.status_code == 401 for r in results)
    bound = BEARER_FAILURE_LIMIT + _TEST_THREAD_CAPACITY - 1
    assert calls["bcrypt"] <= bound, (
        f"{calls['bcrypt']} bcrypt passes for {_CONCURRENT_ATTEMPTS} concurrent "
        f"attempts from one address; the throttle should cap it at {bound}"
    )
