# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The source operations' tests: each new database is a copy of one the migrations built."""

from __future__ import annotations

from chaoscypher_core.testing.database_copy import (  # noqa: F401 — autouse: a new database is copied
    migrated_database,
    new_databases_copied,
)
