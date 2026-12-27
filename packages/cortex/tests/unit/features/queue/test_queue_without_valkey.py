# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The app while Valkey is down, after Cortex had reached it once.

The client counts itself as connected for good, so ``/queue/health`` said "healthy" and
every other queue request was a 500 "unexpected error".
"""

from __future__ import annotations

import socket

import pytest
from fastapi.testclient import TestClient
from valkey.asyncio import Valkey
from valkey.exceptions import AuthenticationError

from chaoscypher_core.queue import queue_client
from chaoscypher_core.queue.monitor import QueueMonitor
from chaoscypher_cortex.app_factory import create_app
from chaoscypher_cortex.shared.auth.dependencies import get_current_username


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """The real app and the real client, at a port where nothing listens."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    client = Valkey(host="127.0.0.1", port=port)
    monkeypatch.setattr(queue_client, "client", client)
    monkeypatch.setattr(queue_client, "monitor", QueueMonitor(client, queue_client.queues))
    monkeypatch.setattr(queue_client, "_connected", True)
    monkeypatch.setattr(queue_client, "_enabled", True)
    app = create_app(schema_only=True)
    app.dependency_overrides[get_current_username] = lambda: "tester"
    # No ``with``: the startup would look for a Valkey of its own.
    return TestClient(app, raise_server_exceptions=False)


def test_the_health_answer_is_true(api: TestClient) -> None:
    response = api.get("/api/v1/queue/health")

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["connected"], body["enabled"]) == ("unavailable", False, True)


def test_the_container_check_stays_healthy(api: TestClient) -> None:
    """Restarting Cortex cannot bring Valkey back."""
    assert api.get("/health").status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/v1/queue/tasks", None),
        ("GET", "/api/v1/queue/tasks/t1", None),
        ("GET", "/api/v1/queue/stats/llm", None),
        ("DELETE", "/api/v1/queue/tasks/t1", None),
        (
            "POST",
            "/api/v1/queue/tasks",
            {"queue": "operations", "operation": "cleanup_orphans", "data": {}},
        ),
    ],
)
def test_requests_that_need_the_queue_are_a_503_with_the_reason(
    api: TestClient, method: str, path: str, body: dict | None
) -> None:
    response = api.request(method, path, json=body)

    assert response.status_code == 503
    assert response.json() == {
        "error": "EXTERNAL_SERVICE_ERROR",
        "message": "Queue service unavailable: Valkey cannot be reached",
        "details": {"service": "Queue", "reason": "Valkey cannot be reached"},
    }


def test_a_wrong_password_is_named_as_such(
    api: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(_task_id: str) -> None:
        raise AuthenticationError("invalid username-password pair")

    monkeypatch.setattr(queue_client, "get_task", refuse)

    response = api.get("/api/v1/queue/tasks/t1")

    assert response.status_code == 503
    assert response.json()["details"]["reason"] == "Valkey refused the login"
