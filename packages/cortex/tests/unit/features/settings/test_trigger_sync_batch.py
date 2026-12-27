# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""sync_auto_embedding_triggers must batch workflow lookups (no N+1)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from sqlmodel import SQLModel

from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
from chaoscypher_core.adapters.sqlite.engine import get_engine
from chaoscypher_core.database.seed import seed_default_triggers, seed_default_workflows
from chaoscypher_core.services.workflows.management.service import WorkflowService
from chaoscypher_core.services.workflows.triggers import TriggerService
from chaoscypher_cortex.features.settings.trigger_sync_service import (
    TriggerSyncService,
)


if TYPE_CHECKING:
    from pathlib import Path


class _FakeAdapter:
    """Adapter stub exposing transaction() context manager."""

    @contextmanager
    def transaction(self):
        yield


def test_sync_uses_batch_workflow_lookup() -> None:
    """A single batch call replaces the per-trigger get_workflow loop."""
    trigger_service = MagicMock()
    trigger_service.list_triggers.side_effect = [
        [
            {"id": "t1", "name": "n1", "workflow_id": "w1"},
            {"id": "t2", "name": "n2", "workflow_id": "w2"},
            {"id": "t3", "name": "n3", "workflow_id": "w3"},
        ],
    ]

    workflow_service = MagicMock()
    workflow_service.list_workflows_by_ids.return_value = [
        {"id": "w1", "is_system": True},
        {"id": "w2", "is_system": False},
        {"id": "w3", "is_system": True},
    ]

    service = TriggerSyncService(
        trigger_service=trigger_service,
        workflow_service=workflow_service,
        adapter=_FakeAdapter(),
    )

    count = service.sync_auto_embedding_triggers(enabled=True)

    # Two of three workflows are system → two triggers updated.
    assert count == 2

    # The N+1 get_workflow per trigger must NOT be used.
    workflow_service.get_workflow.assert_not_called()

    assert workflow_service.list_workflows_by_ids.call_count == 1


def test_the_shipped_trigger_follows_the_setting(tmp_path: Path) -> None:
    """On the seeded row, not a mock: the sync once asked for events no trigger listens to."""
    path = str(tmp_path / "app.db")
    SQLModel.metadata.create_all(get_engine(path), checkfirst=True)
    adapter = SqliteAdapter(path, database_name="default")
    adapter.connect()
    try:
        seed_default_workflows(adapter.session, "default")
        seed_default_triggers(adapter.session, "default")
        adapter.session.commit()
        triggers = TriggerService(adapter, "default")
        sync = TriggerSyncService(
            trigger_service=triggers,
            workflow_service=WorkflowService(adapter, "default"),
            adapter=adapter,
        )

        for enabled in (True, False):
            assert sync.sync_auto_embedding_triggers(enabled=enabled) == 1
            [trigger] = triggers.list_triggers(event_source="node.create")
            assert trigger["enabled"] is enabled
    finally:
        adapter.disconnect()
