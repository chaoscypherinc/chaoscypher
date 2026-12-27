# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Centralized event bus for system-level event recording.

Configure once at startup with an adapter, then emit events from
anywhere. If no adapter is configured (CLI, tests), events are
silently dropped.

Usage:
    from chaoscypher_core.services.events import event_bus

    # At startup:
    event_bus.configure(adapter)

    # Anywhere:
    event_bus.emit("file_uploaded", action="File uploaded: paper.pdf", details={...})

The worker runs tasks of several databases side by side. Each runs inside
``event_bus.writing_to(its adapter)``, so its events land in its own database.
A thread started without the task's context (a bare ``threading.Thread``, an
executor's ``submit``) writes to the worker's database; ``asyncio.to_thread``
hands the context over.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import structlog


if TYPE_CHECKING:
    from collections.abc import Iterator

    from chaoscypher_core.adapters.sqlite import SqliteAdapter

logger = structlog.get_logger(__name__)

# The adapter of the task that is running; the threads and tasks it starts inherit it.
_task_adapter: ContextVar[SqliteAdapter | None] = ContextVar("_task_adapter", default=None)


class EventBus:
    """Singleton event bus for recording system events."""

    def __init__(self) -> None:
        """Initialize the event bus with no adapter."""
        self._adapter: SqliteAdapter | None = None

    def configure(self, adapter: SqliteAdapter) -> None:
        """Set the storage adapter for event persistence.

        Args:
            adapter: Storage adapter exposing ``record_system_event``.
        """
        self._adapter = adapter
        logger.debug("event_bus_configured")

    @contextmanager
    def writing_to(self, adapter: SqliteAdapter) -> Iterator[None]:
        """Write the events emitted inside through ``adapter``, not the configured one."""
        token = _task_adapter.set(adapter)
        try:
            yield
        finally:
            _task_adapter.reset(token)

    def emit(
        self,
        event_type: str,
        *,
        action: str,
        source: str | None = None,
        reason: str | None = None,
        details: dict[str, Any] | None = None,
        database_name: str | None = None,
    ) -> None:
        """Record a system event. Silent no-op if unconfigured.

        Args:
            event_type: Event category (e.g. ``"file_uploaded"``).
            action: Human-readable description of the event.
            source: Who triggered the event (e.g. ``"worker"``).
            reason: Optional human-readable reason string.
            details: Optional dict serialised to JSON for extra context.
            database_name: Scoped database name, if applicable.
        """
        adapter = _task_adapter.get() or self._adapter
        if adapter is None:
            return
        try:
            adapter.record_system_event(
                event_type=event_type,
                action=action,
                source=source,
                reason=reason,
                details=json.dumps(details) if details else None,
                database_name=database_name,
            )
        except Exception:
            logger.debug(
                "event_bus_emit_failed",
                event_type=event_type,
                action=action,
            )

    @property
    def is_configured(self) -> bool:
        """Check if the bus has an adapter."""
        return self._adapter is not None


# Module-level singleton
event_bus = EventBus()
