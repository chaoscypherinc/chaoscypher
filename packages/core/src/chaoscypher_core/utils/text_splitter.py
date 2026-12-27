# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The recursive character splitter the chunker cuts small chunks with.

The rules, and the results to the character, of LangChain's ``RecursiveCharacterTextSplitter``
(MIT licence) as the chunker used it until 2026-12-24: literal separators, each kept at the end
of the text before it, lengths in characters, every chunk stripped. Importing that one class
also imported torch, nltk and sentence_transformers for its siblings: three seconds and 400 MB
before the first chunk. ``test_text_splitter`` compares the two.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence


def split_recursively(
    text: str, *, separators: Sequence[str], chunk_size: int, chunk_overlap: int
) -> list[str]:
    """``text`` in chunks of at most ``chunk_size`` characters where the separators allow it.

    Args:
        text: The text to split.
        separators: Tried in order: the first that is in the text splits it, and a piece still
            too long is split by the ones after it. ``""`` splits into characters.
        chunk_size: The most characters of a chunk.
        chunk_overlap: The most characters a chunk repeats of the one before it.

    Raises:
        ValueError: The sizes make no sense (a size under one, an overlap below zero or over the size).
    """
    if chunk_size <= 0 or not 0 <= chunk_overlap <= chunk_size:
        msg = f"cannot split into chunks of {chunk_size} characters that share {chunk_overlap}"
        raise ValueError(msg)
    found = next((i for i, s in enumerate(separators) if not s or s in text), None)
    # none of them is in the text: it stays whole, whatever its length
    separator = separators[-1] if found is None else separators[found]
    finer = [] if found is None or not separator else separators[found + 1 :]

    chunks: list[str] = []
    short: list[str] = []
    for piece in _pieces(text, separator):
        if len(piece) < chunk_size:
            short.append(piece)
            continue
        chunks.extend(_merged(short, chunk_size, chunk_overlap))
        short = []
        if finer:
            chunks.extend(
                split_recursively(
                    piece, separators=finer, chunk_size=chunk_size, chunk_overlap=chunk_overlap
                )
            )
        else:
            chunks.append(piece)
    chunks.extend(_merged(short, chunk_size, chunk_overlap))
    return chunks


def _pieces(text: str, separator: str) -> list[str]:
    """``text`` cut after every ``separator`` (into characters for ``""``), without empty pieces."""
    if not separator:
        return list(text)
    *ended, last = text.split(separator)
    return [part + separator for part in ended] + ([last] if last else [])


def _merged(pieces: Iterable[str], chunk_size: int, chunk_overlap: int) -> list[str]:
    """Neighbouring ``pieces`` joined up to ``chunk_size``, each chunk starting with the last one's end."""
    chunks: list[str] = []
    current: list[str] = []
    total = 0
    for piece in pieces:
        if total + len(piece) > chunk_size:
            chunks.append("".join(current).strip())
            while total > chunk_overlap or (total + len(piece) > chunk_size and total > 0):
                total -= len(current.pop(0))
        current.append(piece)
        total += len(piece)
    chunks.append("".join(current).strip())
    return [chunk for chunk in chunks if chunk]


__all__ = ["split_recursively"]
