# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The chunker's splitter cuts every text where LangChain's did: stored chunks keep their borders."""

from __future__ import annotations

import random

import pytest
from langchain_text_splitters import RecursiveCharacterTextSplitter

from chaoscypher_core.utils.text_splitter import split_recursively


SENTENCES = [". ", "! ", "? ", "\n\n", "\n", "; ", ", ", " ", ""]
WHITESPACE = ["\n\n", "\n", " ", ""]
NO_LAST_RESORT = [". ", "\n"]
SIZES = [(1, 0), (2, 1), (7, 7), (20, 5), (60, 0), (200, 50), (1000, 200)]
WORDS = [
    "a",
    "word",
    "Über",
    "数据",
    "🙂",
    "x" * 40,
    "3.14",
    "e.g.",
    "“Hi!",
    "end”",
    "\u2028",
    "\t",
]
JOINS = [" ", " ", " ", ". ", "! ", "? ", "; ", ", ", "\n", "\n\n", "\n\n\n", "  ", "", ". . "]


def _text(seed: int) -> str:
    """A text of up to 400 random words and joins, the same for the same seed."""
    rng = random.Random(seed)
    return "".join(rng.choice(WORDS) + rng.choice(JOINS) for _ in range(rng.randrange(400)))


@pytest.mark.parametrize("separators", [SENTENCES, WHITESPACE, NO_LAST_RESORT])
@pytest.mark.parametrize(("size", "overlap"), SIZES)
def test_it_cuts_where_langchain_did(separators: list[str], size: int, overlap: int) -> None:
    langchain = RecursiveCharacterTextSplitter(
        chunk_size=size,
        chunk_overlap=overlap,
        separators=separators,
        length_function=len,
        keep_separator="end",
    )
    texts = ["", " ", ". ", "\n\n", "x", "x" * 500, " lead", "trail. ", *map(_text, range(60))]
    for text in texts:
        ours = split_recursively(
            text, separators=separators, chunk_size=size, chunk_overlap=overlap
        )
        assert ours == langchain.split_text(text), (text[:80], size, overlap)


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (-1, 0), (10, -1), (10, 11)])
def test_sizes_that_make_no_sense_are_refused(size: int, overlap: int) -> None:
    with pytest.raises(ValueError, match="cannot split into chunks"):
        split_recursively("text", separators=SENTENCES, chunk_size=size, chunk_overlap=overlap)
