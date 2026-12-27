# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Every image installs what ``uv.lock`` names, never what PyPI has that day.

The images used to resolve their dependencies afresh, so a release after the lock
(fastapi 0.137, 2026-06-14) broke the shipped image while every test was green.
``install-locked.sh`` is the one way in; a plain ``pip install`` of a runtime
dependency in a Dockerfile brings the old behaviour back.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest


_DOCKER = Path(__file__).resolve().parents[5] / "packages" / "docker"
_PYTHON_IMAGES = [
    p
    for p in sorted(_DOCKER.rglob("Dockerfile*"))
    if "FROM python" in p.read_text(encoding="utf-8")
    and p.parent.name not in {"test", "e2e", "fake-ollama"}
]
_CONTINUED = re.compile(r"\\\n")
_PIP_INSTALL = re.compile(r"pip install ([^&;\n]*)")
# Tools that build wheels or restart a dev server, not what the app imports.
_BUILD_TOOLS = {"pip", "build", "watchdog"}


def _pip_installs(text: str) -> list[list[str]]:
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    return [m.split() for m in _PIP_INSTALL.findall(_CONTINUED.sub(" ", code))]


def test_the_app_images_are_found() -> None:
    names = {str(p.relative_to(_DOCKER)) for p in _PYTHON_IMAGES}
    assert names == {
        "Dockerfile",
        "multi-container/cortex/Dockerfile",
        "multi-container/cortex/Dockerfile.dev",
        "multi-container/interface/Dockerfile",
        "multi-container/neuron/Dockerfile",
        "multi-container/neuron/Dockerfile.dev",
    }


@pytest.mark.parametrize("path", _PYTHON_IMAGES, ids=lambda p: str(p.relative_to(_DOCKER)))
def test_image_dependencies_come_from_the_lock(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "uv.lock" in text
    assert "install-locked.sh" in text
    for args in _pip_installs(text):
        packages = {a for a in args if not a.startswith("-")}
        assert packages <= _BUILD_TOOLS or "--no-deps" in args, args


def test_the_installer_checks_the_lock_and_the_hashes() -> None:
    script = (_DOCKER / "config" / "install-locked.sh").read_text(encoding="utf-8")
    assert "uv export --locked" in script
    assert "--require-hashes" in script
    assert "pip check" in script
