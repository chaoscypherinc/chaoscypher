# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A name in any script works from set-up to a signed-in request.

A header holds Latin-1 only: a name outside it made every signed-in request fail,
the one that would have changed the name included.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from chaoscypher_core.services.local_auth import CredentialsFile
from chaoscypher_cortex.features.local_auth.api import build_router
from chaoscypher_cortex.features.local_auth.service import LocalAuthService
from chaoscypher_cortex.features.local_auth.setup_gate import SetupGate  # noqa: TC001
from chaoscypher_cortex.shared.auth.dependencies import read_auth_header_optional


NAMES = ["admin", "Денис", "山田太郎", "Ελένη", "émile", "50%25 a+b", "a b c", "   ", "x\r\nX: y"]


@pytest.mark.parametrize("name", NAMES)
def test_the_name_arrives_whole(tmp_path: Path, open_gate: SetupGate, name: str) -> None:
    app = FastAPI()
    service = LocalAuthService(
        credentials=CredentialsFile(tmp_path / "creds.json"),
        session_secret=b"y" * 32,
        cookie_ttl_seconds=60,
    )
    app.include_router(
        build_router(
            service,
            cookie_name="cc_session",
            cookie_secure_provider=lambda: False,
            setup_gate=open_gate,
        )
    )
    client = TestClient(app)
    setup = client.post(
        "/api/v1/auth/setup",
        json={
            "username": name,
            "password": "a-Password-1",  # pragma: allowlist secret
            "network_access": "this_computer",
        },
    )
    assert setup.status_code < 300

    verified = client.get("/api/v1/auth/verify")

    assert verified.status_code == 200
    # nginx copies the header's bytes from this answer into the real request.
    header = Headers({"x-auth-user": verified.headers["x-auth-user"]})
    request = Request({"type": "http", "headers": header.raw})
    assert read_auth_header_optional(request) == name
    assert client.get("/api/v1/auth/me").json()["username"] == name
