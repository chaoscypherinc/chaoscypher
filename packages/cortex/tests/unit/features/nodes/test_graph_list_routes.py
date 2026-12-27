# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``GET /nodes`` and ``GET /edges`` over HTTP: what a caller can ask for and what the schema says."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chaoscypher_core.utils.pagination import page_info
from chaoscypher_cortex.features.edges.api import get_edge_service
from chaoscypher_cortex.features.edges.api import router as edges_router
from chaoscypher_cortex.features.nodes.api import get_node_service
from chaoscypher_cortex.features.nodes.api import router as nodes_router
from chaoscypher_cortex.features.nodes.models import PaginatedNodesResponse
from chaoscypher_cortex.shared.auth.dependencies import get_current_username


EMPTY = {"data": [], "pagination": page_info(total=0, page=1, page_size=50)}


@pytest.fixture
def service() -> MagicMock:
    mock = MagicMock()
    mock.list_nodes.return_value = PaginatedNodesResponse.model_validate(EMPTY)
    mock.list_edges.return_value = EMPTY
    return mock


@pytest.fixture
def app(service: MagicMock) -> FastAPI:
    app = FastAPI()
    app.include_router(nodes_router, prefix="/nodes")
    app.include_router(edges_router, prefix="/edges")
    app.dependency_overrides[get_current_username] = lambda: "admin"
    app.dependency_overrides[get_node_service] = lambda: service
    app.dependency_overrides[get_edge_service] = lambda: service
    return app


@pytest.fixture
def client(app: FastAPI) -> Generator[TestClient]:
    with TestClient(app) as client:
        yield client


def test_the_sort_and_the_filters_reach_the_service(client: TestClient, service: MagicMock) -> None:
    query = "/nodes?sort_by=template&sort_order=desc&include_system=false"
    assert client.get(query).status_code == 200
    asked = service.list_nodes.call_args.kwargs
    assert (asked["sort_by"], asked["descending"], asked["include_system"]) == (
        "template",
        True,
        False,
    )

    assert client.get("/edges?sort_by=source&target_node_id=n1").status_code == 200
    asked = service.list_edges.call_args.kwargs
    assert (asked["sort_by"], asked["descending"], asked["target_node_id"]) == (
        "source",
        False,
        "n1",
    )


@pytest.mark.parametrize("query", ["/nodes?sort_by=colour", "/edges?sort_by=label&sort_order=up"])
def test_an_unknown_sort_is_refused(client: TestClient, query: str) -> None:
    assert client.get(query).status_code == 422


def test_the_schema_names_the_pagination_and_the_401_of_every_route(app: FastAPI) -> None:
    spec = app.openapi()
    for name in ("ConnectionsResponse", "CitationListResponse"):
        assert spec["components"]["schemas"][name]["properties"]["pagination"] == {
            "$ref": "#/components/schemas/PaginationMetadata"
        }
    without_401 = [
        f"{method} {path}"
        for path, methods in spec["paths"].items()
        for method, route in methods.items()
        if "401" not in route["responses"]
    ]
    assert without_401 == []
