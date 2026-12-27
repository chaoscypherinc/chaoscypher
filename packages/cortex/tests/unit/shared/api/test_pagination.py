# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""One page arithmetic for every list answer.

Fifteen places counted the pages by hand, and an empty list had no page in
some and one page in others.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import chaoscypher_cortex
from chaoscypher_cortex.shared.api.dependencies import paginate_list
from chaoscypher_cortex.shared.api.models import PaginationMetadata


@pytest.mark.parametrize(
    ("total", "page", "total_pages", "has_next", "has_prev"),
    [
        (0, 1, 1, False, False),
        (10, 1, 1, False, False),
        (11, 1, 2, True, False),
        (11, 2, 2, False, True),
    ],
)
def test_the_pages_of_a_list(
    total: int, page: int, total_pages: int, has_next: bool, has_prev: bool
) -> None:
    expected = {
        "total": total,
        "page": page,
        "page_size": 10,
        "total_pages": total_pages,
        "has_next": has_next,
        "has_prev": has_prev,
    }
    assert (
        PaginationMetadata.for_page(total=total, page=page, page_size=10).model_dump() == expected
    )
    assert paginate_list(list(range(total)), page, 10)["pagination"] == expected


def test_no_slice_counts_pages_by_hand() -> None:
    root = Path(chaoscypher_cortex.__file__).parent
    by_hand = re.compile(r"\w*(?:page_size|per_page) - 1\) //|has_next=page <|\"has_next\": page <")
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if by_hand.search(path.read_text())
    ]
    assert offenders == [], "use PaginationMetadata.for_page or chaoscypher_core.utils.pagination"
