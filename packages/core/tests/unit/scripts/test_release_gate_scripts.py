# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Gate scripts that must fail when they checked nothing, or not everything.

``check_release_version.py`` read the four packages only, so an old ``server.json`` was found after
PyPI and GHCR had the release; a missing file ended in a traceback. ``mutmut_score.py`` passed a run
that had no mutants.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest


_ROOT = Path(__file__).resolve().parents[5]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_VERSIONS = _load("check_release_version")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A tree whose every version is 1.2.3."""
    for pkg in _VERSIONS.PACKAGES:
        folder = tmp_path / "packages" / pkg
        folder.mkdir(parents=True)
        (folder / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    _server(tmp_path, "1.2.3", "1.2.3")
    return tmp_path


def _server(root: Path, version: str, package: str) -> None:
    body = {"version": version, "packages": [{"version": package}]}
    (root / "server.json").write_text(json.dumps(body), encoding="utf-8")


def test_a_tree_of_one_version_passes(tree: Path) -> None:
    assert _VERSIONS.main(["x", "v1.2.3"], tree) == 0


def test_the_real_tree_has_one_version() -> None:
    version = json.loads((_ROOT / "server.json").read_text(encoding="utf-8"))["version"]
    assert _VERSIONS.find_mismatches(f"v{version}", _ROOT) == []


@pytest.mark.parametrize(
    ("version", "package", "field"),
    [("1.2.2", "1.2.3", "server.json version"), ("1.2.3", "1.2.2", "packages[0].version")],
)
def test_an_old_server_json_stops_the_release(
    tree: Path, version: str, package: str, field: str
) -> None:
    _server(tree, version, package)
    (problem,) = _VERSIONS.find_mismatches("v1.2.3", tree)
    assert field in problem
    assert "1.2.2 (tag wants 1.2.3)" in problem


@pytest.mark.parametrize("name", ["packages/cli/pyproject.toml", "server.json"])
def test_a_missing_file_is_named_not_a_traceback(
    tree: Path, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (tree / name).unlink()
    assert _VERSIONS.main(["x", "v1.2.3"], tree) == 1
    assert f"{name}: cannot read" in capsys.readouterr().err


def test_a_mutation_run_without_mutants_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    score = _load("mutmut_score")
    monkeypatch.setattr(score, "_ensure_stats", lambda: {"total": 0})
    assert score.main() == 2


def test_the_model_cards_are_written_into_the_repo_from_any_folder() -> None:
    cards = _load("generate_model_cards")
    assert cards._OUT == _ROOT / "packages/docs/docs/reference/model-cards.md"
