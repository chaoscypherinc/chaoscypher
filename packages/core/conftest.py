# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Top-level pytest conftest for the core package.

The sole purpose of this file is to make mutation testing work.

mutmut copies the package into ``mutants/`` and only mirrors the
modules it mutates. The partial ``mutants/src/chaoscypher_core/`` tree
then sits on ``sys.path`` ahead of the workspace install and shadows
the rest of the package: submodules that the test suite needs
(``chaoscypher_core.testing``, ``.exceptions``, ``.app_config``, ...) are
absent from the partial copy and import fails with ``ModuleNotFoundError``.

So this conftest extends every relevant package's ``__path__`` to also point
at the canonical source tree: missing siblings resolve while the mutated
files keep priority. (The packages load the names they gather at first use,
so importing one here does not import numpy, which mutmut's second pytest
run in the same process could not load again.)

Outside of mutmut this file is a no-op: when the workspace install
already serves ``chaoscypher_core`` the extra ``__path__`` entry is a
duplicate that ``importlib`` deduplicates.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path


def _candidate_src_roots() -> list[Path]:
    """Return ordered candidate locations of the canonical ``src/`` tree.

    ``here`` is the directory containing this file. Under normal pytest
    it is ``packages/core/`` and the canonical source is ``here/src/...``.
    Under mutmut the file is also_copy'd to ``mutants/conftest.py`` so
    ``here`` is ``packages/core/mutants/`` and the canonical source is
    ``here.parent/src/...``. We always want the *canonical* (complete)
    source, NEVER the mutmut copy at ``here/src/...`` (which is partial).
    """
    here = Path(__file__).resolve().parent
    if here.name == "mutants":
        # Inside the mutmut copy -- the parent's src/ is the canonical tree.
        return [here.parent / "src" / "chaoscypher_core"]
    # Normal pytest -- our own src/ is the canonical tree.
    return [here / "src" / "chaoscypher_core"]


def _install_root() -> Path | None:
    """First existing candidate, or *None* if neither resolves."""
    for cand in _candidate_src_roots():
        if cand.is_dir():
            return cand
    return None


def _extend_path(module_name: str, install_root: Path, relative: str) -> None:
    """Append ``install_root / relative`` to ``module.__path__`` if not already."""
    try:
        mod = importlib.import_module(module_name)
    except ModuleNotFoundError:
        return

    mod_path = getattr(mod, "__path__", None)
    if mod_path is None:
        return

    sibling = install_root / relative
    if sibling.is_dir() and str(sibling) not in list(mod_path):
        mod_path.append(str(sibling))


def _prepend_path(module_name: str, mutant_root: Path, relative: str) -> None:
    """Prepend ``mutant_root / relative`` to ``module.__path__`` if present.

    This is the inverse of :func:`_extend_path`: it makes the mutated copy
    win the submodule lookup so that ``from chaoscypher_core.services.llm
    import spend`` loads the mutated ``spend.py`` rather than the editable-
    install copy. Used to defeat the editable-install precedence problem
    inside the mutmut worker.
    """
    try:
        mod = importlib.import_module(module_name)
    except ModuleNotFoundError:
        return

    mod_path = getattr(mod, "__path__", None)
    if mod_path is None:
        return

    sibling = mutant_root / relative
    if not sibling.is_dir():
        return
    sibling_str = str(sibling)
    # Drop any existing occurrence so we end up at index 0.
    while sibling_str in list(mod_path):
        mod_path.remove(sibling_str)
    mod_path.insert(0, sibling_str)


def _bridge() -> None:
    install_root = _install_root()
    if install_root is None:
        return

    # Parents first, so that the leaf modules resolve.
    _extend_path("chaoscypher_core", install_root, ".")
    _extend_path("chaoscypher_core.services", install_root, "services")
    _extend_path("chaoscypher_core.services.llm", install_root, "services/llm")
    _extend_path("chaoscypher_core.services.quality", install_root, "services/quality")
    _extend_path("chaoscypher_core.utils", install_root, "utils")

    # Under mutmut the editable install of chaoscypher_core wins lookup
    # for every submodule, so the mutated files in mutants/src/... are
    # never imported and every mutant trivially "survives". Detect the
    # mutant copy and prepend it on each bridged subpackage's __path__
    # so the mutated sources win. This is a no-op outside mutmut.
    here = Path(__file__).resolve().parent
    mutant_root = here / "src" / "chaoscypher_core"
    # Detect "we're inside mutants/" by checking the install_root is the
    # *parent* candidate (not the same as `here / "src"`).
    if mutant_root.is_dir() and str(install_root) != str(mutant_root):
        _prepend_path("chaoscypher_core.services.llm", mutant_root, "services/llm")
        _prepend_path("chaoscypher_core.services.quality", mutant_root, "services/quality")
        _prepend_path("chaoscypher_core.utils", mutant_root, "utils")
        # Path prepending only affects FUTURE module lookups via __path__.
        # Anything already in sys.modules (e.g. modules imported during
        # pytest startup before this conftest ran, or by mutmut's own
        # discovery pass) keeps pointing at the canonical install copy.
        # When a test then does ``from chaoscypher_core.utils.id import
        # generate_id``, it gets the canonical version — coverage never
        # tracks the mutant copy, mutmut sees the function as "no tests",
        # and ``mutate_only_covered_lines = true`` filters out every
        # mutation. Evict mutated subpackages so they get re-imported
        # from the mutant copy on first use.
        _evict_mutated_subpackages()


def _evict_mutated_subpackages() -> None:
    """Drop pre-imported mutmut-target subpackages from sys.modules.

    Forces the next import of ``chaoscypher_core.utils.*``,
    ``chaoscypher_core.services.llm.*``, and
    ``chaoscypher_core.services.quality.*`` to go through Python's import
    machinery again, where the ``__path__`` prepend above will redirect
    to the mutant copy. Without this, coverage attribution silently
    skips files that were already loaded from the canonical install.
    """
    targets = (
        "chaoscypher_core.utils.",
        "chaoscypher_core.services.llm.",
        "chaoscypher_core.services.quality.",
    )
    for name in list(sys.modules):
        if any(name.startswith(t) for t in targets):
            sys.modules.pop(name, None)


_bridge()
