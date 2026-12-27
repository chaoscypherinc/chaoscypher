# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A backup request says which database it is about, and is refused for another one.

Scheduled backups of several databases can carry the same filename, so after a switch
in another tab a bare filename would replace or delete in the wrong database.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from chaoscypher_core.exceptions import ChaosCypherException
from chaoscypher_cortex.features.backup import api as backup_api
from chaoscypher_cortex.shared.auth.dependencies import get_current_username


NAME = "app_20260101_000000.db"


@pytest.fixture
def service() -> MagicMock:
    """The feature service behind the routes."""
    mock = MagicMock()
    mock.restore_backup.return_value = {
        "database": "active",
        "restored_from": NAME,
        "safety_copy": "app.db.pre_restore",
    }
    mock.list_backups.return_value = [
        {
            "database": "active",
            "filename": NAME,
            "size": 1,
            "created_at": "20260101_000000",
            "scheduled": True,
        }
    ]
    return mock


@pytest.fixture
def client(service: MagicMock) -> TestClient:
    """The backup routes with ``active`` as the active database."""
    app = FastAPI()
    app.include_router(backup_api.router, prefix="/backup")
    app.dependency_overrides[backup_api.get_current_database_name] = lambda: "active"
    app.dependency_overrides[backup_api.get_backup_service] = lambda: service
    app.dependency_overrides[get_current_username] = lambda: "user"

    @app.exception_handler(ChaosCypherException)
    async def _error(_request: object, exc: ChaosCypherException) -> JSONResponse:
        return JSONResponse({"error": exc.code, "message": exc.message}, status_code=409)

    return TestClient(app)


def test_restore_of_the_named_database(client: TestClient, service: MagicMock) -> None:
    """The name matches: restored, and the answer names the database and the safety copy."""
    response = client.post(f"/backup/{NAME}/restore", params={"database": "active"})

    assert response.status_code == 200, response.text
    assert response.json()["database"] == "active"
    assert response.json()["safety_copy"] == "app.db.pre_restore"
    service.restore_backup.assert_called_once_with("active", NAME)


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", f"/backup/{NAME}/restore"), ("DELETE", f"/backup/{NAME}")],
)
def test_what_cannot_be_undone_must_name_a_database(
    client: TestClient, service: MagicMock, method: str, path: str
) -> None:
    """Without a name there is no telling which database the caller meant."""
    assert client.request(method, path).status_code == 422
    service.restore_backup.assert_not_called()
    service.delete_backup.assert_not_called()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", f"/backup/{NAME}/restore"),
        ("DELETE", f"/backup/{NAME}"),
        ("GET", f"/backup/{NAME}/download"),
    ],
)
def test_another_database_is_refused(
    client: TestClient, service: MagicMock, method: str, path: str
) -> None:
    """The active database changed since the list was made: nothing happens to it."""
    response = client.request(method, path, params={"database": "other"})

    assert response.status_code == 409
    assert response.json()["error"] == "CONFLICT"
    assert "'other'" in response.json()["message"]
    service.restore_backup.assert_not_called()
    service.delete_backup.assert_not_called()
    service.get_backup_path.assert_not_called()


def test_list_names_the_database(client: TestClient) -> None:
    """Each entry says which database it is a backup of."""
    entry = client.get("/backup").json()["backups"][0]
    assert entry["database"] == "active"
    assert entry["scheduled"] is True
