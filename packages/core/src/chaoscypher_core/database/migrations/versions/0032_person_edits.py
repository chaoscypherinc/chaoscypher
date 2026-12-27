# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Graph rows keep what a person changed on them: ``person_edits`` on nodes and edges.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-23 21:00:00.000000+00:00

A node's or an edge's text is computed from its sources again whenever a source is deleted
or imported, which undid a person's correction. ``person_edits`` (JSON, nullable) keeps the
fields a person changed, and they are laid over what the sources say. NULL: nothing changed.
A correction made before this left no trace to tell it from what a source wrote, so it is
kept from the next time a person makes it.

``held_person_edits`` keeps the edits of the rows a re-extraction deletes until the source's
next commit writes them again. Its rows go with their source.

Every node that has an edge loses a stale ``orphan`` flag (``true``: no relationship when its
source was committed). From here on writing an edge clears it.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


# Revision identifiers, used by Alembic.
revision: str = "0032"
down_revision: str | Sequence[str] | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ChaosCypher migration metadata — consumed by the runner's tier classifier.
# Tier values: "safe_auto" | "needs_confirmation" | "manual"
CC_TIER: str = "safe_auto"
CC_DESCRIPTION: str = (
    "Add person_edits to graph_nodes and graph_edges and the held_person_edits table: what a "
    "person changed, kept over the sources; clear the orphan flag of nodes that have an edge"
)

_TABLES = ("graph_nodes", "graph_edges")


def upgrade() -> None:
    """Add the nullable column to both tables and the held edits' table; clear stale orphan flags."""
    for table in _TABLES:
        op.add_column(table, sa.Column("person_edits", sa.JSON(), nullable=True))
    op.create_table(
        "held_person_edits",
        sa.Column("source_id", sa.String(), nullable=False),
        sa.Column("row_id", sa.String(), nullable=False),
        sa.Column("edits", sa.JSON(), nullable=False),
        sa.Column("item", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("source_id", "row_id"),
    )
    # The union is read once, so the cost is one pass over each table. The CASE skips a
    # damaged row: json_type raises on invalid JSON, which would stop the whole upgrade.
    op.execute(
        "UPDATE graph_nodes SET properties = json_remove(properties, '$.orphan') "
        "WHERE CASE WHEN json_valid(properties) THEN json_type(properties, '$.orphan') END "
        "= 'true' AND id IN "
        "(SELECT source_node_id FROM graph_edges UNION SELECT target_node_id FROM graph_edges)"
    )


def downgrade() -> None:
    """Drop the table and the column from both tables. The cleared flags were wrong: they stay off."""
    op.drop_table("held_person_edits")
    for table in _TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_column("person_edits")
