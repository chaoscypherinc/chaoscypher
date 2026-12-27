# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Switch off, once, the triggers whose workflows have steps that never ran before.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-23 18:00:00.000000+00:00

Until this release a workflow could not run a tool plugin (``http.request``, ``ai.prompt``
and the others in ``_PLUGIN_TOOLS``), nor any step the builder had saved with a link from
one of its start boxes (``trigger``, ``trigger-…``, ``entry`` or ``entry-…`` in
``depends_on``). Such workflows failed every time; now they run. A trigger on one, made
long ago and forgotten, would start sending requests and calling a model by itself after
the update, so each enabled trigger a person made is switched off when its workflow, or
one nested in it, has such a step.

``triggers.switched_off_by_update`` (NOT NULL, default 0) marks them for the notice in the
interface; switching a trigger on clears it. A migration runs once per database, so a
trigger switched on again stays on, and one made later is never looked at. The shipped
auto-embed trigger is left to the seed, which has its own rule. Row values change, so
``needs_confirmation``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

import sqlalchemy as sa
import structlog
from alembic import op


# Revision identifiers, used by Alembic.
revision: str = "0031"
down_revision: str | Sequence[str] | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ChaosCypher migration metadata — consumed by the runner's tier classifier.
# Tier values: "safe_auto" | "needs_confirmation" | "manual"
CC_TIER: str = "needs_confirmation"
CC_DESCRIPTION: str = (
    "Switch off the triggers whose workflows have steps that never ran before this "
    "release, and mark them in triggers.switched_off_by_update"
)

logger = structlog.get_logger(__name__)

# The tool plugins at this revision. Written out: a migration does not change with the code.
_PLUGIN_TOOLS = frozenset(
    {
        "ai.extract_json",
        "ai.generate_embedding",
        "ai.prompt",
        "ai.vector_search",
        "data.extract",
        "data.merge",
        "http.request",
        "logic.conditional",
        "logic.loop",
        "templates.list",
    }
)
# The ids the builder gave its start boxes, as the workflow validator reads them.
_START_BOX_ID = re.compile(r"entry(-\d+)?|trigger(-.+)?")
_SHIPPED_TRIGGER = "system_trigger_auto_embed_create_v1"


def _links(value: object) -> set[str]:
    """The step ids in a stored ``depends_on``; empty when it holds something else."""
    try:
        links = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return set()
    return {link for link in links if isinstance(link, str)} if isinstance(links, list) else set()


def _workflows_with_new_steps(conn: sa.Connection) -> set[str]:
    """The workflows that have a step which could not run before, themselves or nested."""
    wrapped = {
        row.id: row.system_tool_id
        for row in conn.execute(sa.text("SELECT id, system_tool_id FROM user_tools"))
    }
    steps = conn.execute(
        sa.text("SELECT id, workflow_id, tool_type, tool_id, depends_on FROM workflow_steps")
    ).fetchall()
    step_ids: dict[str, set[str]] = {}
    for step in steps:
        step_ids.setdefault(step.workflow_id, set()).add(step.id)

    found: set[str] = set()
    parents: dict[str, set[str]] = {}
    for step in steps:
        kind = str(step.tool_type).lower()
        if kind == "workflow":
            parents.setdefault(step.tool_id, set()).add(step.workflow_id)
        tool = wrapped.get(step.tool_id) if kind == "user_tool" else step.tool_id
        lost_links = _links(step.depends_on) - step_ids[step.workflow_id]
        start_links = [link for link in lost_links if _START_BOX_ID.fullmatch(link)]
        if start_links or (kind != "workflow" and tool in _PLUGIN_TOOLS):
            found.add(step.workflow_id)

    waiting = list(found)
    while waiting:
        for parent in parents.get(waiting.pop(), set()) - found:
            found.add(parent)
            waiting.append(parent)
    return found


def upgrade() -> None:
    """Add the mark, then switch off and mark the triggers."""
    op.add_column(
        "triggers",
        sa.Column(
            "switched_off_by_update", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    conn = op.get_bind()
    workflows = _workflows_with_new_steps(conn)
    triggers = [
        row.id
        for row in conn.execute(
            sa.text("SELECT id, workflow_id FROM triggers WHERE enabled = 1 AND id != :shipped"),
            {"shipped": _SHIPPED_TRIGGER},
        )
        if row.workflow_id in workflows
    ]
    for trigger_id in triggers:
        conn.execute(
            sa.text("UPDATE triggers SET enabled = 0, switched_off_by_update = 1 WHERE id = :id"),
            {"id": trigger_id},
        )
    if triggers:
        logger.warning(
            "triggers_switched_off_by_update",
            trigger_count=len(triggers),
            trigger_ids=triggers,
            reason="their workflows have steps that never ran before this release",
            hint="check each workflow, then switch its trigger on under Automations > Triggers",
        )


def downgrade() -> None:
    """Drop the mark. The triggers stay off: the older release would only fail their runs."""
    with op.batch_alter_table("triggers") as batch_op:
        batch_op.drop_column("switched_off_by_update")
