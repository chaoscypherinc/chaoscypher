# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``UpgradeService.rollback`` restores through ``restore_database``, never over a live file.

Copying the backup over ``app.db`` corrupted it twice over: leftover WAL frames were
replayed onto the restored file, and a connection still open wrote its own pages back.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from chaoscypher_core.database.migrations.runner import current_revision, upgrade_to_head
from chaoscypher_core.database.migrations.state import set_upgrade_state
from chaoscypher_core.database.migrations.upgrade import UpgradeService


def test_rollback_survives_a_connection_held_across_it(tmp_path: Path) -> None:
    """The restored revision is served, also after the held connection has closed."""
    db = tmp_path / "app.db"
    upgrade_to_head(db)
    backup = tmp_path / "pre-upgrade.db"
    upgrade_to_head(backup)
    holder = sqlite3.connect(str(db))
    try:
        holder.execute("CREATE TABLE left_by_the_upgrade (id INTEGER)")
        holder.commit()
        set_upgrade_state(
            db, ready=False, blocked_on=[], last_backup=str(backup), message="rolled back"
        )
        svc = UpgradeService.__new__(UpgradeService)
        svc.db_path = db

        resp = svc.rollback()
    finally:
        holder.close()

    assert resp.restored_from == str(backup)
    assert resp.revision == current_revision(db)
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()
    assert "left_by_the_upgrade" not in tables
