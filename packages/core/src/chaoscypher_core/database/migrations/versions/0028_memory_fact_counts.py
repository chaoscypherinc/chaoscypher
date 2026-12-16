# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Memories keep what their fact extraction did: ``sources.memory_fact_counts``.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-14 12:00:00.000000+00:00

A memory with packs is extracted by the fact extractor, which drops a fact it cannot stand
behind one at a time, by reason. Each link writes its counts (facts proposed, kept, dropped
by reason, retries) on the memory's row, a JSON object, so an audit reads why a chat gave
the facts it did. NULL for documents and memories without packs. Purely additive: a
nullable column, no row values written, so ``safe_auto``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# Revision identifiers, used by Alembic.
revision: str = "0028"
down_revision: str | Sequence[str] | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ChaosCypher migration metadata — consumed by the runner's tier classifier.
# Tier values: "safe_auto" | "needs_confirmation" | "manual"
CC_TIER: str = "safe_auto"
CC_DESCRIPTION: str = (
    "Add memory_fact_counts to sources: what a memory's fact extraction kept and dropped"
)


def upgrade() -> None:
    """Add the nullable JSON column."""
    op.add_column("sources", sa.Column("memory_fact_counts", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Drop the column."""
    with op.batch_alter_table("sources") as batch_op:
        batch_op.drop_column("memory_fact_counts")
