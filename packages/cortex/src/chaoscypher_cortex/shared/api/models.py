# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared API Models.

Pydantic DTOs that are used across multiple feature slices.

Models are placed here (instead of in a feature's models.py) when they need to be
imported by more than one feature, preventing cross-feature import violations.
"""

from datetime import datetime
from typing import Any, ClassVar, Literal, Self

from pydantic import BaseModel, model_validator

from chaoscypher_core.utils.pagination import page_info


#: The ``sort_order`` query parameter beside a ``sort_by``.
SortOrder = Literal["asc", "desc"]


class PatchModel(BaseModel):
    """Base for a PATCH body whose fields are all optional.

    Every field of such a model is typed ``X | None`` so that it can be left out,
    which also lets a client send an explicit ``null``. ``model_dump(exclude_unset=True)``
    keeps that null, and for a column that cannot be null the write then either fails
    (a 500) or, for a JSON column, stores JSON ``null`` and leaves the row unreadable.
    A subclass names those fields in ``not_nullable``; an explicit null for one is a
    422. Fields it does not name can still be cleared with null.
    """

    not_nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def _reject_explicit_null(self) -> Self:
        """Refuse a null for a field that cannot be cleared."""
        nulled = sorted(
            name
            for name in self.not_nullable & self.model_fields_set
            if getattr(self, name) is None
        )
        if nulled:
            msg = f"{', '.join(nulled)} cannot be null; leave a field out to keep its value"
            raise ValueError(msg)
        return self


class PaginationMetadata(BaseModel):
    """Pagination metadata for paginated list responses."""

    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool

    @classmethod
    def for_page(cls, *, total: int, page: int, page_size: int) -> Self:
        """The metadata of 1-based page ``page`` of ``total`` items (one empty page when none)."""
        return cls(**page_info(total=total, page=page, page_size=page_size))


class TriggerSummaryResponse(BaseModel):
    """Trigger summary for ``GET /triggers`` (no filters or workflow inputs)."""

    id: str
    name: str
    event_source: str
    workflow_id: str
    enabled: bool
    priority: int
    switched_off_by_update: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class TriggerResponse(BaseModel):
    """Trigger response DTO.

    Shared because it is used by both the triggers feature and the workflows
    feature (``GET /workflows/{id}/triggers``).
    """

    id: str
    name: str
    event_source: str
    filters: dict[str, Any]
    workflow_id: str
    workflow_inputs: dict[str, Any] | None
    enabled: bool
    priority: int
    switched_off_by_update: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}
