# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Triggers Models.

Pydantic DTOs for event triggers API requests/responses.

TriggerResponse lives in ``chaoscypher_cortex.shared.api.models`` because it is
used by both the triggers feature and the workflows feature.

SQLModel table definitions are in chaoscypher.adapters.sqlite.models
"""

from typing import Any, Literal

from pydantic import BaseModel

from chaoscypher_cortex.shared.api.models import (
    PaginationMetadata,
    PatchModel,
    TriggerResponse,
    TriggerSummaryResponse,
)


# ============================================================================
# Request/Response Models (Pydantic)
# ============================================================================


class TriggerCreate(BaseModel):
    """Create trigger DTO."""

    name: str
    event_source: str
    filters: dict[str, Any]
    workflow_id: str
    workflow_inputs: dict[str, Any] | None = None
    enabled: bool = True
    priority: int = 0


class TriggerUpdate(PatchModel):
    """Update trigger DTO."""

    not_nullable = frozenset(
        {
            "name",
            "event_source",
            "filters",
            "workflow_id",
            "enabled",
            "priority",
            "switched_off_by_update",
        }
    )

    name: str | None = None
    event_source: str | None = None
    filters: dict[str, Any] | None = None
    workflow_id: str | None = None
    workflow_inputs: dict[str, Any] | None = None
    enabled: bool | None = None
    priority: int | None = None
    # Only ever cleared here: it records what an update did (migration 0031).
    switched_off_by_update: Literal[False] | None = None


class PaginatedTriggersResponse(BaseModel):
    """Paginated response for listing triggers."""

    data: list[TriggerSummaryResponse]
    pagination: PaginationMetadata


__all__ = [
    "PaginatedTriggersResponse",
    "TriggerCreate",
    "TriggerResponse",
    "TriggerSummaryResponse",
    "TriggerUpdate",
]
