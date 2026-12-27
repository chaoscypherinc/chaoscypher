# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The two recipes as the unchanged code computes them, for the tests that change it.

Each is computed whole once per file and worker, and once more after the file's
last test: a recipe that differs from itself with every change undone (a sample
that is not deterministic, a patch that leaked) fails there, where each case used
to compute it a third time.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from chaoscypher_core.testing.recipe_watch import RecipeWatch


@pytest.fixture(scope="module")
def retrieval_watch() -> Iterator[RecipeWatch]:
    """The retrieval recipe (``pins.retrieval_recipe``, through its memo)."""
    from chaoscypher_core.benchmark import pins

    pins._RECIPE_MEMO.clear()  # a memo filled by an earlier file would record no parts
    watch = RecipeWatch(pins.retrieval_recipe)
    yield watch
    pins._RECIPE_MEMO.clear()
    assert not watch.moved(), "the retrieval recipe is not itself with every change undone"


@pytest.fixture(scope="module")
def extraction_watch() -> Iterator[RecipeWatch]:
    """The extraction recipe of the default settings, no domain named."""
    from chaoscypher_core.benchmark.extraction_recipe import extraction_recipe
    from chaoscypher_core.settings import EngineSettings

    watch = RecipeWatch(lambda: extraction_recipe(EngineSettings()))
    yield watch
    assert not watch.moved(), "the extraction recipe is not itself with every change undone"
