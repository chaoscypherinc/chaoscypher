# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The configuration and memory pages match the settings and the compose file.

Each hand-kept list on those pages is read from the page and compared with
what the code or the compose file really takes.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from chaoscypher_core.app_config import Settings
from chaoscypher_core.settings import MemorySettings


_ROOT = Path(__file__).resolve().parents[5]
_DOCS = _ROOT / "packages/docs/docs"
_CONFIGURATION = _DOCS / "getting-started/configuration.md"
_COMPOSE = _ROOT / "packages/docker/docker-compose.yml"
_EXAMPLE = re.compile(
    r"^(?P<var>CHAOSCYPHER_[A-Z_]+)=(?P<value>\S+)\s+# (?P<path>[a-z_.]+)$", re.MULTILINE
)


def _examples() -> list[tuple[str, str, str]]:
    return _EXAMPLE.findall(_CONFIGURATION.read_text(encoding="utf-8"))


def test_the_page_shows_a_plain_and_a_nested_override() -> None:
    assert {path.count(".") for _, _, path in _examples()} == {1, 2}


@pytest.mark.parametrize(("var", "value", "path"), _examples())
def test_a_documented_override_wins_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, var: str, value: str, path: str
) -> None:
    file = tmp_path / "settings.yaml"
    file.write_text("mcp:\n  mode: read\n  memory:\n    wait_seconds: 7\n", encoding="utf-8")
    monkeypatch.setenv(var, value)

    found: object = Settings.load_from_yaml(file)
    for name in path.split("."):
        found = getattr(found, name)

    # Read as settings.yaml would read it: ``false`` on the page is ``False`` here.
    assert found == yaml.safe_load(value)


def test_every_compose_variable_is_on_the_page() -> None:
    read = set(re.findall(r"\$\{([A-Z_]+)", _COMPOSE.read_text(encoding="utf-8")))
    page = _CONFIGURATION.read_text(encoding="utf-8")

    assert read, "no variables found in the compose file"
    assert {name for name in read if f"| `{name}` |" not in page} == set()


def test_the_memory_page_lists_every_setting_with_its_default() -> None:
    settings = (
        (_DOCS / "user-guide/memory.md").read_text(encoding="utf-8").split("\n## Settings\n")[1]
    )
    block = settings.split("```yaml\n")[1].split("```")[0]

    assert yaml.safe_load(block)["mcp"]["memory"] == MemorySettings().model_dump()
