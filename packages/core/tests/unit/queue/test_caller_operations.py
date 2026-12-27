# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``CALLER_OPERATIONS``: what ``POST /queue/tasks`` may enqueue."""

from chaoscypher_core.constants import (
    CALLER_OPERATIONS,
    OP_FETCH_URL,
    OP_IMPORT_CCX,
    OP_INDEX_DOCUMENT,
    OP_RESET_ALL,
    OP_RESET_KNOWLEDGE_BASE,
    OPERATION_QUEUE_ROUTING,
)


def test_every_caller_operation_is_routed() -> None:
    assert set(OPERATION_QUEUE_ROUTING) >= CALLER_OPERATIONS


def test_no_operation_that_takes_a_path_an_address_or_a_reset_is_open_to_callers() -> None:
    internal = {
        OP_INDEX_DOCUMENT,
        OP_IMPORT_CCX,
        OP_FETCH_URL,
        OP_RESET_ALL,
        OP_RESET_KNOWLEDGE_BASE,
        "tool_execution",
        "lexicon_import",
        "execute_step",
    }
    assert not internal & CALLER_OPERATIONS
