# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Shared constants for extraction utilities.

Default limits at which the stream (ai_entities) and the post-hoc parser
(line_parser) look for repetition in an extraction answer (repetition).

These defaults mirror ``ExtractionSettings`` and are kept for callers that
do not have access to a settings instance (e.g. the standalone ``line_parser``
module-level functions).  When a settings instance is available, callers
should read from ``settings.extraction`` instead.
"""

from chaoscypher_core.settings import ExtractionSettings


_DEFAULTS = ExtractionSettings()

# Times one identical relationship line (source, relation, target) may be written
# (repetition.RelationshipRepeatGuard).
LOOP_MAX_SOURCE_TYPE_REPEAT: int = _DEFAULTS.loop_max_source_type_repeat

# Relationship lines for one (source, target) pair before it is checked for repetition.
LOOP_MAX_SAME_PAIR: int = _DEFAULTS.loop_max_same_pair

# The type the line parser gives an entity line whose type column is empty: a placeholder,
# never a type a merge keeps over a stated one (``EntityProcessor.merge_entities``).
UNKNOWN_ENTITY_TYPE: str = "UNKNOWN"
