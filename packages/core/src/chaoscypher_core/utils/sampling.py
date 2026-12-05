# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Evenly spaced sampling — the one quick-depth group picker.

Quick extraction depth reads a handful of chunk groups spread across the
whole document. Every quick-depth site (chunk storage, the extraction
pipeline, the MCP extraction planner) calls :func:`evenly_spaced_indices`
so they agree on which groups are read.
"""


def evenly_spaced_indices(total: int, count: int) -> list[int]:
    """Return ``count`` indices into ``range(total)`` spread from first to last.

    The first and last index are always included when ``count >= 2``, so the
    end of a document is read as well as its start. The old ``total // count``
    step followed by a head slice read only the first half whenever ``total``
    was between ``count`` and ``2 * count``.

    Args:
        total: Number of items to sample from.
        count: Number of indices wanted.

    Returns:
        Ascending, distinct indices; every index when ``count >= total``,
        none when either argument is not positive.
    """
    if total <= 0 or count <= 0:
        return []
    if count >= total:
        return list(range(total))
    if count == 1:
        return [0]
    span = count - 1
    return [(i * (total - 1) + span // 2) // span for i in range(count)]
