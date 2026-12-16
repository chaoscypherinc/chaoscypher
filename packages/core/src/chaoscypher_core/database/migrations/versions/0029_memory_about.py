# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Memories keep the names they are about: ``sources.memory_about``.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-15 12:00:00.000000+00:00

``remember`` takes ``about``, the names a memory is about, offered first to its extraction
as known entities. They reached only the link ``remember`` starts, so a memory linked later
(a relink, or ``mcp.memory.link_on_remember`` off) lost them. The names are kept on the
memory's row (a JSON list, NULL for none) so every link reads the same names. Purely
additive: a nullable column, no row values written, so ``safe_auto``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# Revision identifiers, used by Alembic.
revision: str = "0029"
down_revision: str | Sequence[str] | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ChaosCypher migration metadata — consumed by the runner's tier classifier.
# Tier values: "safe_auto" | "needs_confirmation" | "manual"
CC_TIER: str = "safe_auto"
CC_DESCRIPTION: str = "Add memory_about to sources: the names a memory was remembered as about"


def upgrade() -> None:
    """Add the nullable JSON column."""
    op.add_column("sources", sa.Column("memory_about", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Drop the column."""
    with op.batch_alter_table("sources") as batch_op:
        batch_op.drop_column("memory_about")
