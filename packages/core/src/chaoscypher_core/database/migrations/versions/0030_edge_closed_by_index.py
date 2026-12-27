# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Index the edges a memory closed: ``graph_edges (database_name, closed_by_source_id)``.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-23 12:00:00.000000+00:00

0020 added ``closed_by_source_id`` without an index. Every source release reopens the
edges that source closed (``reopen_edges_closed_by``, once per released source, so a
reset runs it once per source inside the write transaction) and a memory digest reads
them per memory (``edges_closed_by``), each filtered on ``database_name`` and
``closed_by_source_id``; with only ``database_name`` indexed, each call scanned every
edge of the database.

The index is partial (closed edges only). Few edges are closed, so it stays small and an
ordinary edge write does not touch it. A full index would also be picked for every query on
``database_name`` alone, which would then return the closed edges last.

Purely additive: one index, no row values change.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# Revision identifiers, used by Alembic.
revision: str = "0030"
down_revision: str | Sequence[str] | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ChaosCypher migration metadata — consumed by the runner's tier classifier.
# Tier values: "safe_auto" | "needs_confirmation" | "manual"
CC_TIER: str = "safe_auto"
CC_DESCRIPTION: str = (
    "Index graph_edges on (database_name, closed_by_source_id) so releasing a source "
    "reopens the edges it closed without scanning the edge table"
)

INDEX_NAME = "ix_graph_edges_db_closed_by"
INDEX_COLUMNS = ("database_name", "closed_by_source_id")
INDEX_WHERE = "closed_by_source_id IS NOT NULL"


def upgrade() -> None:
    """Create the index."""
    op.create_index(
        INDEX_NAME, "graph_edges", list(INDEX_COLUMNS), sqlite_where=sa.text(INDEX_WHERE)
    )


def downgrade() -> None:
    """Drop the index."""
    op.drop_index(INDEX_NAME, table_name="graph_edges")
