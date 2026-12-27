# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Edges Models.

Pydantic DTOs for edge operations.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from chaoscypher_cortex.shared.api.models import PaginationMetadata


class EdgeEndpoint(BaseModel):
    """The node at one end of an edge, as a list of edges shows it."""

    id: str
    label: str
    template_id: str


class EdgeResponse(BaseModel):
    """Edge response DTO.

    When ``minimal=True`` is used on the list endpoint, ``properties``,
    ``created_at``, and ``updated_at`` are omitted from the response to
    reduce payload size.
    """

    id: str
    template_id: str
    source_node_id: str
    target_node_id: str
    label: str
    properties: dict[str, Any] | None = None
    source_id: str | None = Field(
        default=None,
        description="The home source: the document this edge was extracted from; null for an edge of none.",
    )
    person_made: bool | None = Field(
        default=None, description="Made by a person, not extracted from a source."
    )
    created_at: datetime | None = None
    updated_at: datetime | None = None
    source_node: EdgeEndpoint | None = Field(
        default=None, description="The source node; only on the list, with `with_nodes=true`."
    )
    target_node: EdgeEndpoint | None = Field(
        default=None, description="The target node; only on the list, with `with_nodes=true`."
    )
    corrected_fields: list[str] | None = None
    """What a person set by hand: "label" and property names. Get Edge only, else null."""

    model_config = {"from_attributes": True}


class PaginatedEdgesResponse(BaseModel):
    """Paginated edges response."""

    data: list[EdgeResponse]
    pagination: PaginationMetadata
