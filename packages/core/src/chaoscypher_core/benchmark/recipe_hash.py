# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""One hash over the parts of a recipe: what the retrieval and the extraction recipe are made of.

A recipe is the hash of what the code does to fixed samples. Each part is
computed only when it is asked for, so a guard test can stop at the first part
that differs from the unchanged code's (``chaoscypher_core.testing.recipe_watch``)
instead of running every sample to the end for each of its hundred cases.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping


RecipePart = Callable[[], Iterable[str]]
"""Computes one part of a recipe: the strings it contributes, in order."""


def hash_parts(parts: Mapping[str, RecipePart]) -> str:
    """The SHA-256 of every part's strings in order, joined by the unit separator, as 64 hex chars."""
    texts = (text for part in parts.values() for text in part())
    return hashlib.sha256("\x1f".join(texts).encode("utf-8")).hexdigest()


__all__ = ["RecipePart", "hash_parts"]
