# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Guards on the Makefile, the commit hooks and the release workflow.

Each holds two places to one fact that used to be kept in step by hand:

* ``make help`` lists every target: it was typed out and left out ``e2e``, ``docker-down``,
  ``test-all``, ``docs`` and ``types``.
* The commit hooks run the ruff and vulture of ``uv.lock``: ruff was twelve patches behind, so a
  commit and CI could disagree about one line.
* The hooks fire for every file their script reads: a change to a gate script did not run that
  script's tests, and a file in ``scripts/`` without its licence header passed the commit.
* The docs name the uv floor of ``pyproject.toml``.
* The publish fallback of ``auto-tag.yml`` also publishes to the MCP Registry, which does not
  follow a run started by the workflow's own token.
* ``auto-tag.yml`` hands a step's output to the shell through ``env:``, never as part of the script.
* The nightly e2e run fails, not skips, when its LLM stand-in does not answer.
"""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml


_ROOT = Path(__file__).resolve().parents[5]
_WORKFLOWS = _ROOT / ".github" / "workflows"
_MAKEFILE = (_ROOT / "Makefile").read_text(encoding="utf-8")
_HOOK_REPOS = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))[
    "repos"
]
_PYPROJECT = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))

# Targets of the Makefile itself, not of the person reading its help.
_NOT_IN_HELP = {"help", "test-cov-internal"}


def _targets() -> set[str]:
    return set(re.findall(r"^([a-z0-9-]+):(?!=)", _MAKEFILE, re.MULTILINE))


def test_make_help_lists_every_target() -> None:
    make = shutil.which("make")
    if make is None:
        pytest.skip("make is not installed")
    done = subprocess.run(  # noqa: S603 - a fixed command
        [make, "-s", "help"], cwd=_ROOT, capture_output=True, text=True, check=True
    )
    listed = re.findall(r"^  make (\S+) +\S", done.stdout, re.MULTILINE)
    assert sorted(listed) == sorted(_targets() - _NOT_IN_HELP)


def test_every_target_is_phony() -> None:
    """A file or folder named like a target (``docs``, ``security``) would stop it from running."""
    phony = {
        name
        for line in re.findall(r"^\.PHONY:(.*)$", _MAKEFILE, re.MULTILINE)
        for name in line.split()
    }
    assert phony == _targets()


@pytest.mark.parametrize("package", ["ruff", "vulture"])
def test_a_commit_hook_runs_the_locked_version(package: str) -> None:
    lock = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))
    (locked,) = [p["version"] for p in lock["package"] if p["name"] == package]
    (rev,) = [
        repo["rev"]
        for repo in _HOOK_REPOS
        if re.search(rf"/{package}(-pre-commit)?$", repo["repo"])
    ]
    assert rev == f"v{locked}", f"bump the {package} hook in .pre-commit-config.yaml"


def _hook_files(hook_id: str) -> re.Pattern[str]:
    (files,) = [
        hook["files"] for repo in _HOOK_REPOS for hook in repo["hooks"] if hook["id"] == hook_id
    ]
    return re.compile(files)


def test_a_changed_gate_script_runs_its_tests_at_commit() -> None:
    files = _hook_files("lint-claude-selftest")
    missed = [
        p.name for p in (_ROOT / "scripts").glob("*.py") if not files.search(f"scripts/{p.name}")
    ]
    assert not missed


def test_the_licence_header_hook_fires_for_every_tree_its_script_reads() -> None:
    spec = importlib.util.spec_from_file_location(
        "check_spdx_headers", _ROOT / "scripts" / "check_spdx_headers.py"
    )
    assert spec is not None
    assert spec.loader is not None
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    files = _hook_files("check-spdx-headers")
    missed = [
        root
        for root, glob, _ in guard._TARGETS
        if not files.search(f"{root}/x/y{Path(glob).suffix}")
    ]
    assert not missed


@pytest.mark.parametrize(
    ("page", "mention"),
    [
        ("README.md", r"\[uv\]\([^)]*\) (\S+)\+"),
        ("CONTRIBUTING.md", r"\*\*uv (\S+)\+\*\*"),
        ("packages/docs/docs/getting-started/installation.md", r"^\| uv \| (\S+)\+ \|"),
    ],
)
def test_the_docs_name_the_enforced_uv_floor(page: str, mention: str) -> None:
    path = _ROOT / page
    if not path.exists():
        pytest.skip(f"{page} is not in this checkout")
    (named,) = re.findall(mention, path.read_text(encoding="utf-8"), re.MULTILINE)
    assert f">={named}" == _PYPROJECT["tool"]["uv"]["required-version"]


def _steps() -> list[tuple[str, dict[str, Any]]]:
    return [
        (path.name, step)
        for path in sorted(_WORKFLOWS.glob("*.yml"))
        for job in yaml.safe_load(path.read_text(encoding="utf-8")).get("jobs", {}).values()
        for step in job.get("steps", [])
    ]


def test_the_publish_fallback_covers_the_registry() -> None:
    (fallback,) = [
        step
        for name, step in _steps()
        if name == "auto-tag.yml"
        and step.get("name") == "Start the publishes if the tag push started nothing"
    ]
    started = re.findall(r"^\s*gh workflow run (publish-\S+\.yml)", fallback["run"], re.MULTILINE)
    assert started == ["publish-ghcr.yml", "publish-pypi.yml", "publish-mcp-registry.yml"]


def test_the_tagging_scripts_take_no_step_output_as_script_text() -> None:
    scripts = [str(step.get("run", "")) for name, step in _steps() if name == "auto-tag.yml"]
    assert any(scripts) and not any("${{" in script for script in scripts)


def test_the_nightly_e2e_run_fails_when_its_llm_does_not_answer() -> None:
    api_runs = [
        step
        for name, step in _steps()
        if name == "e2e.yml" and "pytest e2e/api" in str(step.get("run"))
    ]
    assert len(api_runs) == 2
    assert all(step["env"].get("E2E_REQUIRE_LLM") == "1" for step in api_runs)
