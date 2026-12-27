# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for the public-export internal-refs guard (scripts/check_no_internal_refs.py).

The guard fails if any *shipped* file references a private ``internal/<entry>``
path, which would become a dangling pointer (and leak private names) in the
public export. These tests pin behavior: what is private is read from the tree
itself and a name it once had stays private, every kind of file is read in any
encoding, a missing file is skipped instead of crashing, and a clean tree passes.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


_ROOT = Path(__file__).resolve().parents[5]


def _load_guard():
    """Import scripts/check_no_internal_refs.py as a module."""
    script_path = _ROOT / "scripts" / "check_no_internal_refs.py"
    spec = importlib.util.spec_from_file_location("check_no_internal_refs", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_GUARD = _load_guard()

# The private entries of the sample trees below. References are assembled at
# runtime so this test file does not itself contain a forbidden literal (the
# guard scans packages/, so a verbatim string would trip it on its own test).
_PRIVATE = frozenset({"plans", "BASELINE.md"})


def _ref(*parts: str) -> str:
    return "/".join(("internal", *parts))


_BAD = f"see {_ref('plans', 'secret-thing.md')} for details"


def _hits(root: Path, *paths: str) -> list[str]:
    return _GUARD.find_internal_refs(root, list(paths), _PRIVATE)


def _put(root: Path, path: str, text: str) -> str:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text + "\n", encoding="utf-8")
    return path


def test_what_is_private_is_read_from_the_tree() -> None:
    """The names were a hand list, so a new folder or a top-level file was never looked for."""
    paths = [
        "README.md",
        _ref("plans", "a.md"),
        _ref("new-folder", "deep", "b.md"),
        _ref("BASELINE.md"),
        *(_ref(name) for name in _GUARD.MENTIONS_ALLOWED),
    ]
    assert _GUARD.private_entries(paths) == {"plans", "new-folder", "BASELINE.md"}


@pytest.mark.parametrize(
    "path",
    [
        "packages/core/thing.py",
        "Makefile",
        ".github/workflows/ci.yml",
        "tools/policy.yml",
        # none of these was in the old lists of folders, root files and suffixes
        ".gitignore",
        "conftest.py",
        ".claude/settings.json",
        "packages/docker/config/nginx.conf",
        "a-new-folder/x.txt",
    ],
)
def test_finds_a_reference_in_any_shipped_file(tmp_path: Path, path: str) -> None:
    hits = _hits(tmp_path, _put(tmp_path, path, f"# {_BAD}"))
    assert len(hits) == 1
    assert hits[0].startswith(f"{path}:1: ")


@pytest.mark.parametrize(
    ("line", "found"),
    [
        (f"in {_ref('BASELINE.md')}.", True),
        (f"!{_ref('plans')}/*.log", True),
        (f"../{_ref('plans', 'x.md')}", True),
        ("the internal API of the module is documented here", False),
        (_ref("plans-of-others", "x.md"), False),
        ("@mui/material/" + _ref("Transition.mjs"), False),
        (f"x{_ref('plans', 'a.md')}", False),
        (_ref("TODO.md"), False),
    ],
)
def test_which_lines_count_as_a_reference(tmp_path: Path, line: str, found: bool) -> None:
    assert bool(_hits(tmp_path, _put(tmp_path, "packages/a.md", line))) is found


@pytest.mark.parametrize("encoding", ["latin-1", "utf-16", "utf-16-be"])
def test_finds_a_reference_in_any_encoding(tmp_path: Path, encoding: str) -> None:
    """A file that was not UTF-8 used to be skipped without a word."""
    (tmp_path / "notes.md").write_bytes(f"caf\xe9\n{_BAD}\n".encode(encoding))
    (hit,) = _hits(tmp_path, "notes.md")
    assert hit.startswith("notes.md:2: ")


def test_skips_a_file_that_is_not_there(tmp_path: Path) -> None:
    assert _hits(tmp_path, "deleted-but-still-tracked.md") == []


@pytest.mark.parametrize("private", [frozenset(), frozenset({"BASELINE.md"})])
def test_a_name_the_tree_no_longer_has_stays_forbidden(
    tmp_path: Path, private: frozenset[str]
) -> None:
    """Also without a private tree at all: the public repository's own check."""
    path = _put(tmp_path, "packages/a.md", _BAD)
    assert len(_GUARD.find_internal_refs(tmp_path, [path], private)) == 1


def test_does_not_scan_internal_tree(tmp_path: Path) -> None:
    # internal/ itself is never shipped, so refs inside it must be ignored.
    assert _hits(tmp_path, _put(tmp_path, _ref("plans", "x.md"), _BAD)) == []


def test_finds_every_private_repo_name(tmp_path: Path) -> None:
    """A private repo name in a docstring or a workflow is caught at commit time (#808).

    Until 2026-10-17 only the weekly export gate looked for these, so a test docstring naming
    the dev repo passed every commit and PR check and blocked that week's public snapshot.
    A checkout without the private tree still looks for them.
    """
    for i, marker in enumerate(_GUARD.PRIVATE_REPO_MARKERS):
        path = _put(tmp_path, f"packages/core/t{i}.py", f'"""Found on {marker} in October."""')
        assert len(_GUARD.find_internal_refs(tmp_path, [path], frozenset())) == 1


def test_the_public_repo_name_is_not_private(tmp_path: Path) -> None:
    public = "/".join(("chaoscypherinc", "chaoscypher"))
    path = _put(tmp_path, "packages/core/thing.py", f"# see https://github.com/{public}/issues")
    assert _hits(tmp_path, path) == []


def test_the_allowed_mentions_are_entries_that_exist() -> None:
    """An entry that is renamed or removed must not leave a hole behind in the allowed set."""
    private_tree = _ROOT / "internal"
    if not private_tree.is_dir():
        pytest.skip("no private tree in this checkout")
    assert {path.name for path in private_tree.iterdir()} >= _GUARD.MENTIONS_ALLOWED
