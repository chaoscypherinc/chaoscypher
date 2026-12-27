# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Trigger System - Event-Driven Workflow Automation.

Provides event-driven workflow trigger execution with CRUD management.

Architecture:
- management/: CRUD operations, history and statistics (TriggerService)
- engine/: Execution engine (TriggerExecutor)

Example:
    from chaoscypher_core.services.workflows.triggers import (
        TriggerService,
        TriggerExecutor,
    )

    # Manage triggers
    service = TriggerService(storage, database_name)
    triggers = service.list_triggers(workflow_id="wf_123")

    # Execute triggers
    executor = TriggerExecutor(
        trigger_service=service,
        workflow_service=workflow_svc,
        ...
    )
    await executor.dispatch_event("node.create", data)

"""

# Management: CRUD and statistics
# Engine: Execution
from chaoscypher_core.services.workflows.triggers.engine import TriggerExecutor
from chaoscypher_core.services.workflows.triggers.management import TriggerService


__all__ = [
    # Engine
    "TriggerExecutor",
    # Management
    "TriggerService",
]
