# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Databases Service.

Business logic for multi-database management.
"""

from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.app_config import get_config_manager
from chaoscypher_core.database.core_types_guard import pre_core_types_notice
from chaoscypher_core.database.engine import (
    database_exists,
    get_db_path,
    get_engine,
    init_database,
)
from chaoscypher_core.database.migrations.gate import serving_state
from chaoscypher_core.exceptions import InvalidStateError, NotFoundError, ValidationError
from chaoscypher_core.queue import queue_client
from chaoscypher_core.queue.task_database import cancel_database_tasks
from chaoscypher_cortex.features.databases.models import (
    CurrentDatabaseResponse,
    DatabaseListResponse,
    DatabaseResponse,
    DatabaseSwitchResponse,
)


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings
    from chaoscypher_core.database.repository import DatabaseRepository

logger = structlog.get_logger(__name__)


class DatabasesService:
    """Service for multi-database operations."""

    def __init__(self, database_repository: DatabaseRepository, settings: Settings):
        """Initialize databases service.

        Args:
            database_repository: DatabaseRepository instance
            settings: Settings instance

        """
        self.database_repository = database_repository
        self.settings = settings

    def list_databases(self) -> DatabaseListResponse:
        """List all available databases."""
        databases = self.database_repository.list_databases()
        return DatabaseListResponse(
            databases=[DatabaseResponse.model_validate(db.model_dump()) for db in databases]
        )

    def get_current_database(self) -> CurrentDatabaseResponse:
        """Get the currently active database, with its notice (a database from before the core types)."""
        current_db_name = self.settings.current_database

        db_info = self.database_repository.get_database(current_db_name)
        if not db_info:
            msg = "Database"
            raise NotFoundError(msg, current_db_name)

        notice = (
            pre_core_types_notice(get_engine(current_db_name), current_db_name)
            if database_exists(current_db_name)
            else None
        )
        return CurrentDatabaseResponse(
            current=current_db_name,
            info=DatabaseResponse.model_validate(db_info.model_dump()),
            notice=notice,
        )

    def switch_database(self, name: str) -> DatabaseSwitchResponse:
        """Switch to a different database.

        The database is opened (created, upgraded, seeded) before anything is saved, and
        the save is the last step: it writes the setting and puts it to use in one call.
        A failure before it leaves the app on the database it was on.

        Args:
            name: Database name to switch to

        Returns:
            Switch response with success status

        Raises:
            NotFoundError: If the database does not exist (mapped to 404 at
                the Cortex error boundary).
            InvalidStateError: If the database waits on an upgrade (409): every page
                of the app would be the Maintenance page after the switch.

        """
        # Verify database exists
        db_info = self.database_repository.get_database(name)
        if not db_info:
            msg = "Database"
            raise NotFoundError(msg, name)

        # As at startup, whether it exists or not: one last opened by an older version
        # is behind this one's schema. Idempotent.
        init_database(name)
        state = serving_state(get_db_path(name))
        if not state.ready:
            raise InvalidStateError(state.message, details={"blocked_on": state.blocked_on})

        get_config_manager().update_settings({"current_database": name})

        logger.info("database_switched", database_name=name)

        return DatabaseSwitchResponse(
            success=True,
            message=f"Database switched to '{name}' successfully. Refresh the page to load the new database.",
            database=name,
        )

    def get_database(self, name: str) -> DatabaseResponse:
        """Get information about a specific database."""
        db_info = self.database_repository.get_database(name)
        if not db_info:
            msg = "Database"
            raise NotFoundError(msg, name)

        return DatabaseResponse.model_validate(db_info.model_dump())

    def create_database(self, name: str) -> DatabaseResponse:
        """Create a new database.

        Args:
            name: Database name (alphanumeric, underscores, hyphens)

        Returns:
            Created database info

        Raises:
            ValidationError: Propagated from DatabaseRepository when the
                name is invalid or the database already exists (mapped to
                400 at the Cortex error boundary).

        """
        db_info = self.database_repository.create_database(name)
        return DatabaseResponse.model_validate(db_info.model_dump())

    async def delete_database(self, name: str) -> bool:
        """Delete a database, its jobs first.

        A job left behind would run on the next database of that name and bring
        the deleted one's sources back. A queue that does not answer does not
        stop the delete: Cortex can run without one.

        Args:
            name: Database name to delete

        Returns:
            False when the queue did not answer, so jobs may be left.

        Raises:
            ValidationError: If deleting the currently active database, or
                propagated from DatabaseRepository when the database does
                not exist (mapped to 400 at the Cortex error boundary).
            InvalidStateError: If a worker is still on one of its jobs (409).
                All its jobs are cancelled by then, so a later try goes through.

        """
        # Safety check - cannot delete current database
        current_db = self.settings.current_database
        if name == current_db:
            msg = "Cannot delete the currently active database. Switch to another database first."
            raise ValidationError(msg)

        # Nothing is cancelled for a delete that is refused.
        self.database_repository.check_deletable(name)
        jobs_cancelled = await self._cancel_jobs(name)

        self.database_repository.delete_database(name)
        return jobs_cancelled

    async def _cancel_jobs(self, name: str) -> bool:
        """Cancel the database's jobs; False when the queue did not answer."""
        if not queue_client.is_enabled:
            return True
        try:
            running = await cancel_database_tasks(queue_client, name)
        except Exception as exc:
            logger.warning(
                "database_delete_jobs_not_cancelled",
                database_name=name,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            return False
        if running:
            msg = (
                f"Database '{name}' was not deleted: a worker is still on its jobs ({running}). "
                "They are cancelled. Try again when they have ended."
            )
            raise InvalidStateError(msg, details={"running_jobs": running})
        return True
