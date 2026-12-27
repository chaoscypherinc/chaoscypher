# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Cross-slice summary DTOs composed by aggregator features.

These DTOs originate in individual sibling features (counts, llm, pause,
queue, workflows) but are also consumed by aggregator slices such as
``dashboard``. Centralising them here lets aggregators depend only on
``shared/models`` instead of reaching across to sibling feature modules.

Each originating feature re-imports its summary DTO from this module to
preserve its existing endpoint contract.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class CountsResponse(BaseModel):
    """Resource counts response."""

    knowledge_nodes: int
    links: int
    templates: int
    workflows: int
    lenses: int
    sources: int
    awaiting_confirmation: int = 0

    model_config = {"from_attributes": True}


class LLMStatsResponse(BaseModel):
    """LLM queue stats response."""

    data: dict[str, Any]


class SystemPauseStatusResponse(BaseModel):
    """Body for GET /api/v1/system/processing/status."""

    paused: bool
    paused_at: datetime | None = None
    reason: str | None = None
    # Who paused: ``user`` via the API, or ``health_monitor`` for an
    # automatic safety pause. The service has always produced it; the
    # model silently dropped it until 2026-09-17 (pydantic ``extra="ignore"``).
    paused_by: str | None = None


class QueueStatsByName(BaseModel):
    """Statistics of one queue.

    Shape comes from ``QueueMonitor.get_queue_stats`` — queued/running
    are live counts of the pending sorted set and running set;
    ``workers`` is 1 when the health key is present, otherwise 0. The
    ``completed_recent`` / ``failed_recent`` counters are currently
    always 0 (placeholder for future windowed stats).
    """

    queue: str = Field(description="Queue name.")
    queued: int = Field(description="Tasks currently waiting in the pending sorted set.")
    running: int = Field(description="Tasks currently being processed by a worker.")
    completed_recent: int = Field(
        default=0,
        description="Tasks completed in the recent window (placeholder — always 0 today).",
    )
    failed_recent: int = Field(
        default=0,
        description="Tasks failed in the recent window (placeholder — always 0 today).",
    )
    workers: int = Field(
        default=0,
        description="1 if a worker health key is present for this queue, else 0.",
    )


class QueueStatsResponse(BaseModel):
    """Queue statistics response."""

    queues: list[QueueStatsByName]
    note: str | None = None


class GlobalWorkflowStatsResponse(BaseModel):
    """API response model for global workflow stats."""

    total_workflows: int
    active_workflows: int
    inactive_workflows: int
    total_executions: int
    successful_executions: int
    failed_executions: int
    cancelled_executions: int
    success_rate: float
