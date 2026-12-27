# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Whether a recipe moves under a change, without computing all of it each time.

The guard tests of the benchmark's recipes change one piece of code a case and
assert the recipe is another. Computing the whole recipe before, during and
after each of some two hundred cases was a third of the unit suite's time
(2026-12-24). :class:`RecipeWatch` computes it whole once and keeps every part
(:func:`~chaoscypher_core.benchmark.recipe_hash.hash_parts`); under a change it
runs the same function, whose hash of the parts is another one as soon as one
part differs, so the samples behind that part are not run. The function's own
steps around the hash (its memo, its settings, its callers) run as they are. A
recipe that did not move is computed to its end, so a guard no sample sees
fails as it always did.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from itertools import zip_longest
from typing import Any
from unittest import mock

from chaoscypher_core.benchmark import recipe_hash


class _Recorded:
    """One ``hash_parts`` call of the unchanged code: every part's texts, its seconds, the hash."""

    def __init__(self, parts: Mapping[str, recipe_hash.RecipePart]) -> None:
        """Compute every part of ``parts``, timed."""
        self._texts: dict[str, list[str]] = {}
        self._seconds: dict[str, float] = {}
        for name, part in parts.items():
            start = time.perf_counter()
            self._texts[name] = list(part())
            self._seconds[name] = time.perf_counter() - start
        self.digest = _hash_parts({name: self._part(name) for name in self._texts})

    def _part(self, name: str) -> recipe_hash.RecipePart:
        """The recorded part ``name``, as :func:`hash_parts` takes it."""
        return lambda: self._texts[name]

    def compare(self, parts: Mapping[str, recipe_hash.RecipePart]) -> str:
        """The recorded hash when ``parts`` are the recorded ones, else another one, quickest part first.

        A sample the change makes crash counts as moved, not as a failure, when its handler
        answers the error as text or a quicker part differs; any other exception is raised.
        """
        if list(parts) != list(self._texts):
            return self._another(repr(list(parts)))
        for name in sorted(parts, key=self._seconds.__getitem__):
            for now, before in zip_longest(parts[name](), self._texts[name]):
                if now != before:
                    return self._another(f"{name}: {now}")
        return self.digest

    def _another(self, difference: str) -> str:
        """A hash that is not the recorded one (what the whole recipe hashes to is never needed)."""
        return _hash_parts({"recorded": lambda: [self.digest], "difference": lambda: [difference]})


_hash_parts = recipe_hash.hash_parts
"""The real function, which a watch puts its own in the place of."""


class RecipeWatch:
    """A recipe as the unchanged code computes it, and whether it has moved since."""

    def __init__(self, compute: Callable[[], Any]) -> None:
        """Compute the recipe whole: make the watch before changing anything.

        Args:
            compute: Calls the recipe function (as its callers do) and returns its value.

        Raises:
            RuntimeError: ``compute`` hashed no parts (a memo answered: clear it first).
        """
        self._compute = compute
        self._calls: list[_Recorded] = []

        def record(parts: Mapping[str, recipe_hash.RecipePart]) -> str:
            """Compute the parts whole and keep them."""
            self._calls.append(_Recorded(parts))
            return self._calls[-1].digest

        with mock.patch.object(recipe_hash, "hash_parts", record):
            self.recipe = compute()
        if not self._calls:
            msg = "the watched recipe hashed no parts: a memo answered, so nothing was recorded"
            raise RuntimeError(msg)

    def moved(self, compute: Callable[[], Any] | None = None) -> bool:
        """Whether the recipe is another one now. It stops at the first part that differs.

        Args:
            compute: Computes the recipe to compare, when it is not the watched call itself
                (the same function with other settings).
        """
        calls = iter(self._calls)

        def compare(parts: Mapping[str, recipe_hash.RecipePart]) -> str:
            """The recorded hash of the same call, or another one as soon as a part differs."""
            recorded = next(calls, None)
            return _hash_parts(parts) if recorded is None else recorded.compare(parts)

        with mock.patch.object(recipe_hash, "hash_parts", compare):
            return bool((compute or self._compute)() != self.recipe)


__all__ = ["RecipeWatch"]
