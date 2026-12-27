# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The page arithmetic behind every ``{data, pagination}`` answer."""

from __future__ import annotations

from typing import TypedDict


class PageInfo(TypedDict):
    """The ``pagination`` block of a list answer."""

    total: int
    page: int
    page_size: int
    total_pages: int
    has_next: bool
    has_prev: bool


def page_info(*, total: int, page: int, page_size: int) -> PageInfo:
    """What to say of 1-based page ``page`` of ``total`` items: an empty list is one empty page."""
    total_pages = max(1, (total + page_size - 1) // page_size)
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "has_next": page < total_pages,
        "has_prev": page > 1,
    }
