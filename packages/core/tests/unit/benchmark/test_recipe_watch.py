# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``RecipeWatch`` says "moved" exactly when the whole recipe would hash differently."""

from __future__ import annotations

import hashlib

import pytest

from chaoscypher_core.benchmark import recipe_hash
from chaoscypher_core.testing.recipe_watch import RecipeWatch


class _Recipe:
    """A recipe of three parts whose texts a test edits, counting the texts it computed."""

    def __init__(self) -> None:
        self.parts = {"one": ["a"], "two": ["b", "c", "d"], "three": ["e"]}
        self.setting = 1
        self.computed = 0

    def _texts(self, name: str):
        for text in self.parts[name]:
            self.computed += 1
            yield text

    def compute(self) -> str:
        """As a real recipe does: a hash of the parts, cut and joined with a setting."""
        digest = recipe_hash.hash_parts({n: lambda n=n: self._texts(n) for n in self.parts})
        return f"{digest[:12]}-{self.setting}"


def test_the_hash_is_the_sha256_of_every_text_joined_in_order() -> None:
    """The recipes' formula from before the parts were lazy: a cached graph keeps its key."""
    recipe = _Recipe()
    whole = hashlib.sha256(b"a\x1fb\x1fc\x1fd\x1fe").hexdigest()
    assert recipe.compute() == f"{whole[:12]}-1"
    assert RecipeWatch(recipe.compute).recipe == recipe.compute()


def test_an_unchanged_recipe_has_not_moved_and_is_computed_whole() -> None:
    recipe = _Recipe()
    watch = RecipeWatch(recipe.compute)
    recipe.computed = 0
    assert not watch.moved()
    assert recipe.computed == 5


@pytest.mark.parametrize(
    "parts",
    [
        {"one": ["x"], "two": ["b", "c", "d"], "three": ["e"]},
        {"one": ["a"], "two": ["b", "c", "x"], "three": ["e"]},
        {"one": ["a"], "two": ["b", "c"], "three": ["e"]},
        {"one": ["a"], "two": ["b", "c", "d", "e"], "three": ["e"]},
        {"one": ["a"], "two": ["b", "c", "d"]},
        {"one": ["a"], "two": ["b", "c", "d"], "three": ["e"], "four": ["f"]},
    ],
    ids=["first", "last-of-a-part", "one-fewer", "one-more", "part-gone", "part-added"],
)
def test_any_difference_in_any_part_moves_it(parts: dict[str, list[str]]) -> None:
    recipe = _Recipe()
    watch = RecipeWatch(recipe.compute)
    before = recipe.compute()
    recipe.parts = parts
    assert watch.moved()
    assert recipe.compute() != before


def test_it_stops_at_the_first_text_that_differs() -> None:
    recipe = _Recipe()
    watch = RecipeWatch(recipe.compute)
    recipe.parts["two"] = ["x", "c", "d"]
    recipe.computed = 0
    assert watch.moved()
    assert recipe.computed <= 3  # the two short parts at most, and the text that differs


def test_a_change_outside_the_parts_moves_it() -> None:
    """The recipe function's own steps count: what it does with the hash, and its settings."""
    recipe = _Recipe()
    watch = RecipeWatch(recipe.compute)
    recipe.setting = 2
    assert watch.moved()
    recipe.setting = 1
    assert not watch.moved()


def test_a_function_that_drops_the_hash_has_not_moved() -> None:
    """A part that differs counts only through the value the function returns."""
    recipe = _Recipe()
    watch = RecipeWatch(lambda: recipe.compute() and "fixed")
    recipe.parts["one"] = ["x"]
    assert not watch.moved()


def test_a_recipe_a_memo_answers_cannot_be_watched() -> None:
    with pytest.raises(RuntimeError, match="hashed no parts"):
        RecipeWatch(lambda: "from a memo")
