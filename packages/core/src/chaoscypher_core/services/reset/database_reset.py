# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Database Reset Service.

Handles nuclear reset operation: the database becomes a new one, with only the defaults in it.

Extracted from ResetService to follow Single Responsibility Principle.
"""

import asyncio
import shutil
import tempfile
from pathlib import Path
from typing import Any

import structlog

from chaoscypher_core.adapters.sqlite.engine import evict_engine
from chaoscypher_core.app_config import get_settings
from chaoscypher_core.database.adapter_factory import get_sqlite_adapter
from chaoscypher_core.database.backup import restore_database
from chaoscypher_core.database.engine import get_db_path, init_database
from chaoscypher_core.queue import queue_client
from chaoscypher_core.repo_factories.search_factory import (
    create_search_tables,
    invalidate_search_repository,
)
from chaoscypher_core.services.sources.source_folders import delete_folders_of_sources
from chaoscypher_core.utils.filelock import lock_file, unlock_file


logger = structlog.get_logger(__name__)


class DatabaseResetService:
    """Reset service for complete database reinitialization.

    Responsibility: Replace everything in app.db with a new database's content (nuclear option).
    """

    def __init__(self, database_name: str):
        """Initialize database reset service.

        Args:
            database_name: Name of the database

        """
        self.database_name = database_name
        self.settings = get_settings()

    async def reset_all(self) -> dict[str, Any]:
        """Nuclear option — empty the database and start again with the defaults.

        This removes ALL data:
        - app.db's content (graph, sources, search indices, chats, workflows)
        - graphs/ directory (residual from earlier deployments; removed if present)
        - The sources' uploaded files, once the rows are gone (what cannot be
          deleted is left to the worker's orphan-file sweep)
        - imports/ (uploads of earlier versions; removed if present)
        - Queue history (task records and recent lists)

        A new database is built and seeded beside the old one, then copied over its
        content in one transaction (``restore_database``), as a restore does. The file
        is never deleted: the other processes that have it open (Cortex, the worker,
        ``chaoscypher mcp``) go on with the new content, instead of writing to a file
        that is gone, and a failure before the copy changes nothing.

        Returns:
            Dictionary with reset statistics

        """
        logger.warning("database_reset_initiated", database_name=self.database_name)

        data_dir = Path(self.settings.paths.data_dir)
        db_dir = data_dir / self.settings.paths.databases_subdir / self.database_name
        source_ids = self._source_ids()
        await asyncio.to_thread(self._start_again, db_dir)

        uploads = await asyncio.to_thread(
            delete_folders_of_sources,
            source_ids,
            staging_dir=db_dir / "sources",
            data_dir=data_dir,
            database_name=self.database_name,
        )

        for leftover in ("graphs", "imports"):
            folder = db_dir / leftover
            if folder.exists():
                await asyncio.to_thread(shutil.rmtree, folder)
                logger.info("reset_directory_deleted", folder=str(folder))

        # Clear queue history
        logger.info("clearing_queue_history")
        if queue_client.is_available and queue_client.client is not None:
            valkey = queue_client.client
            try:
                # Clear all task records and recent lists
                await queue_client.clear_all_stats()

                # Also delete all task records for safety
                deleted_tasks = 0
                async for key in valkey.scan_iter(match="queue:task:*"):
                    await valkey.delete(key)
                    deleted_tasks += 1

                # Delete all result records
                async for key in valkey.scan_iter(match="queue:result:*"):
                    await valkey.delete(key)

                logger.info("queue_history_cleared", deleted_tasks=deleted_tasks)
            except Exception as e:
                logger.warning(
                    "queue_clear_failed",
                    error_type=type(e).__name__,
                    error_message=str(e),
                )
        else:
            logger.warning("queue_client_unavailable_skipping_cleanup")

        # Count what was created after reinitialization
        adapter = get_sqlite_adapter(database_name=self.database_name)
        try:
            workflows_created = adapter.count_workflows(database_name=self.database_name)
            system_tools_created = adapter.count_system_tools()
            triggers_created = adapter.count_triggers(database_name=self.database_name)
        finally:
            adapter.disconnect()

        logger.warning("database_reset_complete")

        action = "Database emptied and reinitialized"
        if source_ids is None:
            action += ". The uploaded files could not be looked up, so some may remain"

        return {
            "status": "complete",
            "action": action,
            **uploads,
            "workflows_created": workflows_created,
            "system_tools_created": system_tools_created,
            "triggers_created": triggers_created,
        }

    def _source_ids(self) -> set[str] | None:
        """Return the ids of the sources the reset is about to remove, None when unknown.

        A database too damaged to list them is one a person resets: the reset goes
        on, says that files may remain, and leaves them to the worker's sweep.
        """
        try:
            adapter = get_sqlite_adapter(database_name=self.database_name)
            try:
                return adapter.list_source_ids(self.database_name)
            finally:
                adapter.disconnect()
        except Exception:
            logger.warning(
                "reset_could_not_list_sources", database_name=self.database_name, exc_info=True
            )
            return None

    def _start_again(self, db_dir: Path) -> None:
        """Replace the database's content with that of a new, seeded database."""
        db_path = get_db_path(self.database_name)
        db_dir.mkdir(parents=True, exist_ok=True)
        with open(db_dir / ".reset.lock", "w", encoding="utf-8") as lock:
            # One reset at a time, so a folder found here is a killed one's.
            lock_file(lock, blocking=True)
            try:
                for leftover in db_dir.glob(".reset_*"):
                    shutil.rmtree(leftover, ignore_errors=True)
                with tempfile.TemporaryDirectory(prefix=".reset_", dir=db_dir) as folder:
                    self._copy_in_a_new_database(Path(folder), db_path)
            finally:
                unlock_file(lock)
        invalidate_search_repository()
        logger.info("database_emptied", db_path=str(db_path))

    def _copy_in_a_new_database(self, folder: Path, db_path: Path) -> None:
        """Build a seeded database in ``folder``, then copy it over ``db_path``'s content."""
        fresh = get_db_path(self.database_name, data_dir=str(folder))
        try:
            init_database(self.database_name, data_dir=str(folder))
            # The search tables are made by the first search, not by a migration. A
            # process that has made them already would not make them again.
            create_search_tables(fresh)
            restore_database(fresh, db_path)
        finally:
            evict_engine(fresh)  # Windows does not delete an open file
