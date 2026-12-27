# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Pause/resume orchestration service.

Wraps PauseRepository with four behaviors the repository layer
doesn't own:

1. Resume-triggered immediate recovery — calling recover_source on
   SourceRecovery so the user sees the pipeline kick back into motion
   within a second instead of waiting up to a full reconciler interval.
2. Observability logs — structured structlog events on every
   pause/resume action so the operational timeline is visible in
   production dashboards.
3. The extraction line moves on: a resume queues the next waiting source.
4. Bulk resume's per-source error isolation — one failing
   recover_source call should not abort the bulk operation.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import ConflictError, NotFoundError
from chaoscypher_core.operations.extraction.extraction_finalizer import (
    dispatch_next_waiting_extraction,
)


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings
    from chaoscypher_cortex.features.pause.repository import PauseRepository


logger = structlog.get_logger(__name__)


class PauseService:
    """Pause and resume sources and the whole system.

    On resume, calls SourceRecovery.recover_source for instant
    feedback — users shouldn't have to wait for the next periodic
    pass.
    """

    def __init__(
        self,
        *,
        repository: PauseRepository,
        source_recovery: Any,
        adapter: Any,
        settings: Settings,
    ) -> None:
        """Initialize the service.

        Args:
            repository: PauseRepository for adapter delegation.
            source_recovery: A SourceRecovery-compatible object with
                an async ``recover_source(source_id, database_name)``
                method. Tests typically use AsyncMock here.
            adapter: The SqliteAdapter the recovery runs against. Each
                concurrent bulk-resume recovery is wrapped in
                ``adapter.session_scope()`` so gathered recoveries never
                interleave on the shared fallback session (the
                2026-05-20 silent-data-loss race).
            settings: Application settings, for the extraction a resume queues.
        """
        self.repository = repository
        self.source_recovery = source_recovery
        self.adapter = adapter
        self.settings = settings

    # --- Per-source --------------------------------------------------------

    async def pause_source(
        self,
        *,
        source_id: str,
        database_name: str,
        reason: str | None,
    ) -> None:
        """Pause a single source. No recovery side-effects.

        Raises:
            NotFoundError: When no source row matches ``source_id`` in
                ``database_name``.
            ConflictError: When an MCP client is extracting the source.
        """
        updated = self.repository.pause_source(
            source_id=source_id,
            database_name=database_name,
            reason=reason,
        )
        if updated == 0:
            if not self.repository.source_exists(source_id=source_id, database_name=database_name):
                raise NotFoundError("Source", source_id)
            raise ConflictError(
                "An MCP client is extracting this source, so it cannot be paused.",
                details={"source_id": source_id},
            )
        logger.info(
            "source_paused",
            source_id=source_id,
            scope="source",
            reason=reason,
        )

    async def resume_source(
        self,
        *,
        source_id: str,
        database_name: str,
    ) -> None:
        """Resume a single source and kick off immediate recovery.

        Raises:
            NotFoundError: When no source row matches ``source_id`` in
                ``database_name``.
        """
        updated = self.repository.resume_source(source_id=source_id, database_name=database_name)
        if updated == 0:
            raise NotFoundError("Source", source_id)
        # Before the recovery, which queues no second task for a source that has one.
        await dispatch_next_waiting_extraction(self.adapter, database_name, self.settings)
        await self.source_recovery.recover_source(source_id=source_id, database_name=database_name)
        logger.info(
            "source_resumed",
            source_id=source_id,
            scope="source",
            recovery_triggered=True,
        )

    async def pause_sources(
        self,
        *,
        source_ids: list[str],
        database_name: str,
        reason: str | None,
    ) -> int:
        """Bulk-pause. Returns the number of rows updated."""
        count = self.repository.pause_sources(
            source_ids=source_ids,
            database_name=database_name,
            reason=reason,
        )
        logger.info("sources_paused_bulk", count=count, reason=reason)
        return count

    async def resume_sources(
        self,
        *,
        source_ids: list[str],
        database_name: str,
    ) -> int:
        """Bulk-resume. Fires recover_source for each requested source.

        A failure on any one recover_source call is logged and
        swallowed so the bulk resume completes for the remaining
        sources — partial progress is preferable to zero progress.
        """
        count = self.repository.resume_sources(source_ids=source_ids, database_name=database_name)
        await dispatch_next_waiting_extraction(self.adapter, database_name, self.settings)

        async def _recover_one(sid: str) -> None:
            """Recover a single source, logging and swallowing per-source failures."""
            try:
                # Per-task session scope: the gathered recoveries would
                # otherwise all resolve adapter.session to the shared
                # fallback SafeSession and interleave ORM state on it
                # (mirrors the neuron reconcile loops' pattern).
                async with self.adapter.session_scope():
                    await self.source_recovery.recover_source(
                        source_id=sid, database_name=database_name
                    )
            except Exception as err:
                # Per-source failures are logged but do not block the rest.
                logger.exception(
                    "bulk_resume_recovery_error",
                    source_id=sid,
                    error=str(err),
                )

        await asyncio.gather(*(_recover_one(sid) for sid in source_ids))
        logger.info("sources_resumed_bulk", count=count)
        return count

    # --- System-wide -------------------------------------------------------

    async def pause_system(self, *, reason: str | None) -> None:
        """Set the global processing_paused flag."""
        self.repository.pause_system(reason=reason, paused_by="user")
        logger.info("system_paused", scope="system", reason=reason)

    async def resume_system(self) -> None:
        """Clear the global processing_paused flag.

        Intentionally does NOT walk every non-terminal source and
        call recover_source. The next periodic reconciler pass will
        pick them up. Walking the table from an API handler would
        scale poorly and hold the request open for too long. The one
        source next in line for an extraction is queued here: the
        reconciler leaves it alone when its ``auto_analyze`` is off.
        """
        self.repository.resume_system()
        await dispatch_next_waiting_extraction(
            self.adapter, self.settings.current_database, self.settings
        )
        logger.info("system_resumed", scope="system")

    async def list_events(
        self,
        *,
        event_type: str | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        """List recent system events through the repository layer."""
        return self.repository.list_system_events(event_type=event_type, limit=limit)

    async def clear_events(self) -> int:
        """Delete all system events. Returns the number deleted."""
        deleted = self.repository.clear_system_events()
        logger.info("system_events_cleared", deleted=deleted)
        return deleted

    async def get_system_status(self) -> dict[str, Any]:
        """Read the singleton SystemState and return the API shape."""
        state = self.repository.get_system_state()
        return {
            "paused": state.get("processing_paused", False),
            "paused_at": state.get("processing_paused_at"),
            "reason": state.get("processing_paused_reason"),
            "paused_by": state.get("paused_by"),
        }
