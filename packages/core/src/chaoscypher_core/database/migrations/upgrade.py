# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Upgrade orchestration service and DTOs.

Reads and mutates the chaoscypher_upgrade_state table, invokes Alembic
apply/rollback, and returns DTOs consumed by both the Cortex HTTP API
and the CLI ``chaoscypher db migrate`` command.

Lives in core so CLI and HTTP callers share the same code path without
either side crossing package boundaries.
"""

from __future__ import annotations

from pathlib import Path

import structlog
from pydantic import BaseModel, Field

from chaoscypher_core.database.backup import backup_database, restore_database
from chaoscypher_core.database.engine import get_db_path
from chaoscypher_core.exceptions import NotFoundError, ValidationError
from chaoscypher_core.database.migrations.gate import serving_state
from chaoscypher_core.database.migrations.runner import (
    current_revision,
    ensure_stamped,
    is_first_build,
    pending_revisions,
    upgrade_to_head,
)
from chaoscypher_core.database.migrations.startup import (
    build_if_new,
    restoring,
    settle_interrupted_restore,
    settle_nothing_pending,
    upgrade_lock,
)
from chaoscypher_core.database.migrations.state import (
    clear_upgrade_state,
    get_upgrade_state,
    record_successful_upgrade,
    set_upgrade_state,
)
from chaoscypher_core.database.migrations.tiers import (
    MigrationTier,
    hold_lines,
    read_migration_info,
)


logger = structlog.get_logger(__name__)


class PendingMigration(BaseModel):
    """One row of the pending-migration list surfaced to the UI."""

    revision: str = Field(description="Alembic revision id.")
    tier: MigrationTier = Field(description="Risk classification.")
    description: str = Field(description="Plain-language summary for the UI.")
    hold: list[str] = Field(
        default_factory=list,
        description=(
            "The changes this migration would make to your data; non-empty means it "
            "waits for confirmation."
        ),
    )


class PendingMigrationsResponse(BaseModel):
    """Response body for GET /upgrade/pending."""

    ready: bool = Field(description="True if the app is ready to serve requests.")
    blocked_on: list[PendingMigration] = Field(
        default_factory=list,
        description="Migrations blocking the app. Empty when ready=True.",
    )
    message: str = Field(default="", description="Human-readable status message.")
    last_backup: str | None = Field(
        default=None,
        description="Path to the pre-upgrade backup, or null if no backup exists.",
    )
    last_applied: list[str] = Field(
        default_factory=list,
        description=(
            "Revisions a silent startup auto-upgrade applied. Non-empty (with "
            "data_changing=True) signals a data-changing upgrade ran without "
            "blocking; the UI surfaces a dismissible notice + rollback."
        ),
    )
    data_changing: bool = Field(
        default=False,
        description="True if a silently auto-applied migration changed data.",
    )
    put_back: bool = Field(
        default=False,
        description=(
            "True when a person restored a backup from before the pending migrations: "
            "the app waits for the older version, or for the person to upgrade again."
        ),
    )
    first_build: bool = Field(
        default=False,
        description=(
            "True when the database has no schema yet: applying builds it to head, "
            "with no backup and nothing to confirm."
        ),
    )


class ApplyResponse(BaseModel):
    """Response body for POST /upgrade/apply."""

    applied: list[str] = Field(description="Revision ids that were applied.")
    current_revision: str | None = Field(description="Revision the DB is now stamped at.")
    backup_path: str | None = Field(description="Pre-apply backup location.")


class RollbackResponse(BaseModel):
    """Response body for POST /upgrade/rollback."""

    restored_from: str = Field(description="Backup file the DB was restored from.")
    revision: str | None = Field(description="Revision after restore.")


class UpgradeService:
    """Surface the migration state and drive apply/rollback.

    Thin layer over the core migration helpers; every DB-touching
    operation delegates to functions in
    ``chaoscypher_core.database.migrations`` so the CLI and HTTP API
    share the same code path.
    """

    def __init__(self, database_name: str) -> None:
        """Bind the service to the database at ``database_name``."""
        self.db_path: Path = get_db_path(database_name)

    def pending(self) -> PendingMigrationsResponse:
        """Return upgrade state and the list of unapplied migrations."""
        state = serving_state(self.db_path)
        revisions = pending_revisions(self.db_path)
        infos = [read_migration_info(r) for r in revisions]
        first_build = bool(revisions) and is_first_build(self.db_path)
        return PendingMigrationsResponse(
            ready=state.ready,
            blocked_on=[
                PendingMigration(
                    revision=info.revision,
                    tier=info.tier,
                    description=info.description,
                    hold=[] if first_build else hold_lines(info, self.db_path),
                )
                for info in infos
            ],
            message=state.message,
            last_backup=state.last_backup,
            last_applied=state.last_applied,
            data_changing=state.data_changing,
            put_back=state.put_back,
            first_build=first_build,
        )

    def apply(self) -> ApplyResponse:
        """Apply all pending migrations, backing up first if needed.

        Runs whole under the database's upgrade lock, reading what is pending only
        once it holds it: a startup run (a first build, or an upgrade) may have
        finished while this waited. A database with no schema yet is built as
        opening it would build it (``build_if_new``): no backup, no upgrade record.
        A pre-Alembic one is stamped at the baseline first, as at startup.
        """
        with upgrade_lock(self.db_path):
            settle_interrupted_restore(self.db_path)
            revisions = pending_revisions(self.db_path)
            if build_if_new(self.db_path):
                logger.info("upgrade_built_new_database", revisions=revisions)
                return ApplyResponse(
                    applied=revisions,
                    current_revision=current_revision(self.db_path),
                    backup_path=None,
                )
            ensure_stamped(self.db_path)
            return self._apply_locked(pending_revisions(self.db_path))

    def _apply_locked(self, revisions: list[str]) -> ApplyResponse:
        """Upgrade an existing database to head, under the upgrade lock."""
        if not revisions:
            settle_nothing_pending(self.db_path)
            return ApplyResponse(
                applied=[],
                current_revision=current_revision(self.db_path),
                backup_path=None,
            )
        state = get_upgrade_state(self.db_path)

        # A blocked state's backup is the one the startup run just took for these
        # pending migrations. A ready record's is an earlier upgrade's, kept for its
        # notice and rollback: never this upgrade's. Without one, take one now.
        backup_path = state.last_backup if not state.ready else None
        if backup_path is None:
            result = backup_database(self.db_path, label=f"pre-{revisions[0]}")
            backup_path = str(result.backup_path)
            # Persist the fresh backup path BEFORE running the upgrade: if
            # upgrade_to_head raises, rollback() reads only the durable
            # state row — a path held in this local variable would be lost
            # and the operator told "No backup available" while the backup
            # sits on disk.
            set_upgrade_state(
                self.db_path,
                ready=state.ready,
                blocked_on=state.blocked_on,
                last_backup=backup_path,
                message=state.message,
                last_applied=state.last_applied,
                data_changing=state.data_changing,
                put_back=state.put_back,
            )

        upgrade_to_head(self.db_path)

        # Mirror the startup runner: a data-changing apply keeps the backup
        # path (and applied revisions) in the state row so rollback stays
        # possible right after the operator confirmed it — clear_upgrade_state
        # would null last_backup the moment the upgrade succeeded.
        data_changing = any(
            info.tier is not MigrationTier.SAFE_AUTO
            for info in (read_migration_info(r) for r in revisions)
        )
        if data_changing:
            record_successful_upgrade(
                self.db_path,
                applied=revisions,
                last_backup=backup_path,
                data_changing=True,
            )
        else:
            clear_upgrade_state(self.db_path)

        logger.info(
            "upgrade_applied",
            revisions=revisions,
            backup=backup_path,
        )
        return ApplyResponse(
            applied=revisions,
            current_revision=current_revision(self.db_path),
            backup_path=backup_path,
        )

    def rollback(self) -> RollbackResponse:
        """Restore the database from the pre-upgrade backup, and keep it there.

        It stays blocked afterwards (``put_back``): the next start of this version
        would otherwise apply the same upgrade again. The older version, once it
        runs, clears the block.

        Raises:
            ValidationError: If no pre-upgrade backup is recorded (mapped
                to HTTP 400 at the Cortex error boundary).
            NotFoundError: If the recorded backup file is missing from
                disk (mapped to HTTP 404).
        """
        state = get_upgrade_state(self.db_path)
        if not state.last_backup:
            msg = "No backup available to roll back to."
            raise ValidationError(msg)

        backup_path = Path(state.last_backup)
        if not backup_path.exists():
            raise NotFoundError("Backup", str(backup_path))

        # The upgrade gate should already be keeping workers out; a writer that
        # got past it is waited for, and an interrupted copy changes nothing.
        with restoring(self.db_path):
            restore_database(backup_path, self.db_path)

        rev = current_revision(self.db_path)
        logger.warning(
            "upgrade_rolled_back",
            restored_from=str(backup_path),
            revision=rev,
        )
        return RollbackResponse(
            restored_from=str(backup_path),
            revision=rev,
        )


__all__ = [
    "ApplyResponse",
    "PendingMigration",
    "PendingMigrationsResponse",
    "RollbackResponse",
    "UpgradeService",
]
