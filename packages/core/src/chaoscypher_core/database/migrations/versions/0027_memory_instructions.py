# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Memories keep the person's own instructions: ``sources.memory_instructions``.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-13 12:00:00.000000+00:00

``remember`` takes ``instructions``, a list of short lines on what to keep ("Don't keep
what I say about my job"), added to the extraction prompt for that memory. The lines are
kept on the memory's row (a JSON list, NULL for none) so a relink reads the same lines.
Purely additive: a nullable column, no row values written, so ``safe_auto``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# Revision identifiers, used by Alembic.
revision: str = "0027"
down_revision: str | Sequence[str] | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ChaosCypher migration metadata — consumed by the runner's tier classifier.
# Tier values: "safe_auto" | "needs_confirmation" | "manual"
CC_TIER: str = "safe_auto"
CC_DESCRIPTION: str = (
    "Add memory_instructions to sources: the lines a memory was remembered with on what to keep"
)


def upgrade() -> None:
    """Add the nullable JSON column."""
    op.add_column("sources", sa.Column("memory_instructions", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Drop the column."""
    with op.batch_alter_table("sources") as batch_op:
        batch_op.drop_column("memory_instructions")
