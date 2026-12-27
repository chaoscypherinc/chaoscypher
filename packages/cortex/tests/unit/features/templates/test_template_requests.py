# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What the template routes refuse before the service sees it."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chaoscypher_cortex.features.sources import chunks_api
from chaoscypher_cortex.features.templates import api
from chaoscypher_cortex.shared.auth.dependencies import get_current_username


@pytest.fixture
def service() -> MagicMock:
    return MagicMock()


@pytest.fixture
def client(service: MagicMock) -> TestClient:
    app = FastAPI()
    app.include_router(api.router, prefix="/templates")
    app.include_router(chunks_api.router, prefix="/sources")
    app.dependency_overrides[get_current_username] = lambda: "someone"
    app.dependency_overrides[api.get_template_service] = lambda: service
    app.dependency_overrides[chunks_api.get_source_service] = lambda: service
    return TestClient(app)


@pytest.mark.parametrize(
    "body", [{"embedding": [1.0]}, {"embedding_model": "m"}, {"embedding_dimensions": 1}]
)
def test_an_edit_cannot_write_the_vector(
    client: TestClient, service: MagicMock, body: dict[str, Any]
) -> None:
    assert client.patch("/templates/t1", json=body).status_code == 422
    service.update_template.assert_not_called()


def test_a_template_type_is_node_or_edge(client: TestClient, service: MagicMock) -> None:
    answer = client.post("/templates", json={"name": "Mine", "template_type": "banana"})

    assert answer.status_code == 422
    service.create_template.assert_not_called()


@pytest.mark.parametrize("path", ["/templates", "/sources/s1/templates"])
def test_a_mistyped_filter_is_refused(client: TestClient, path: str) -> None:
    """It answered an empty list, as if there were no such templates."""
    assert client.get(path, params={"template_type": "nodes"}).status_code == 422
