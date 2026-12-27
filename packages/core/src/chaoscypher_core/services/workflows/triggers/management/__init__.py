# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Trigger Management - CRUD Operations and Statistics.

Provides CRUD operations for event triggers and execution statistics tracking.

Components:
- TriggerService: Create, read, update, delete triggers; their history and statistics

Example:
    from chaoscypher_core.services.workflows.triggers.management import TriggerService

    # Create service
    service = TriggerService(storage, database_name)
    triggers = service.list_triggers(enabled=True)

"""

from chaoscypher_core.services.workflows.triggers.management.service import TriggerService


__all__ = [
    "TriggerService",
]
