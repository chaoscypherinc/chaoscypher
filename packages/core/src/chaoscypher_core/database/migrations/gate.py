# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Whether a database may be used right now: the question every gate asks.

The upgrade record alone cannot answer it. A process killed between putting an old backup
in place and recording the block leaves a record that says "ready" over an older schema.
The gates (Cortex's middleware, the worker, ``/upgrade/pending``) ask here instead. They
wait or stop; none of them upgrades.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from chaoscypher_core.database.migrations.runner import (
    current_revision,
    head_revision,
    is_first_build,
    pending_revisions,
)
from chaoscypher_core.database.migrations.state import UpgradeState, get_upgrade_state


if TYPE_CHECKING:
    from pathlib import Path


# Beside the database while a backup is copied over it (``startup.restoring``).
_RESTORE_MARK = ".restore_running"

RESTORE_RUNNING_MESSAGE = (
    "A backup is being put back over this database. If this stays for long, the restore "
    "was cut short: restart Chaos Cypher, and it sorts it out."
)
BEHIND_MESSAGE = (
    "This database is behind this version of Chaos Cypher. Restart Chaos Cypher, "
    "or apply the upgrade; a backup is taken first."
)


def restore_mark(db_path: Path) -> Path:
    """The file that says a restore of ``db_path`` is running, or was cut short."""
    return db_path.with_name(f"{db_path.name}{_RESTORE_MARK}")


def serving_state(db_path: Path) -> UpgradeState:
    """The upgrade record, but ready only when nothing is pending and no restore is under way.

    A database with no schema yet keeps its record: opening it builds it.
    """
    state = get_upgrade_state(db_path)
    if not state.ready:
        return state
    if restore_mark(db_path).exists():
        return replace(state, ready=False, message=RESTORE_RUNNING_MESSAGE)
    if current_revision(db_path) == head_revision() or is_first_build(db_path):
        return state
    pending = pending_revisions(db_path)
    if not pending:
        return state
    return replace(state, ready=False, blocked_on=pending, message=BEHIND_MESSAGE)


__all__ = ["BEHIND_MESSAGE", "RESTORE_RUNNING_MESSAGE", "restore_mark", "serving_state"]
