# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The CLI config reference's env-var table matches the real loader.

``packages/docs/docs/reference/cli/config.md`` labels each variable either
"Fallback default" (an explicit ``settings.yaml`` value wins) or "True
override" (the variable wins). Every "Fallback default" row is driven
through ``Settings.load_from_yaml`` with both a file value and the env var
set, so a row whose variable actually overrides the file fails here — the
Lexicon pair was documented as fallbacks while the loader re-applied them
after the YAML merge.

``getting-started/configuration.md`` shows how any setting is set from the
environment. Each example there is driven through the same loader, so an example
whose name does not reach the setting beside it fails.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from chaoscypher_core.app_config import Settings
from chaoscypher_core.exceptions import ConfigError


_CONFIG_MD = Path(__file__).resolve().parents[5] / "packages/docs/docs/reference/cli/config.md"
_CONFIGURATION_MD = _CONFIG_MD.parents[2] / "getting-started/configuration.md"
_EXAMPLE = re.compile(
    r"^(?P<var>CHAOSCYPHER_[A-Z_]+__[A-Z_]+)=(?P<value>'[^']*'|\S+)\s+# ", re.MULTILINE
)
_ROW = re.compile(r"^\| `(?P<var>[A-Z_]+)` \| `(?P<field>[a-z_.]+)` \| (?P<behavior>.+) \|$")

# For each fallback row: the value written to settings.yaml and the env
# value that must NOT win. A new fallback row needs an entry here.
_PROBES: dict[str, tuple[str, str]] = {
    "CHAOSCYPHER_LLM_PROVIDER": ("openai", "anthropic"),
    "OPENAI_API_KEY": ("sk-file", "sk-env"),
    "ANTHROPIC_API_KEY": ("sk-ant-file", "sk-ant-env"),
    "GEMINI_API_KEY": ("gm-file", "gm-env"),
}


def _fallback_rows() -> list[tuple[str, str]]:
    rows = []
    for line in _CONFIG_MD.read_text(encoding="utf-8").splitlines():
        match = _ROW.match(line)
        if match and match["behavior"].strip() == "Fallback default":
            rows.append((match["var"], match["field"]))
    return rows


def test_table_is_parsed() -> None:
    assert _fallback_rows(), f"no 'Fallback default' rows parsed from {_CONFIG_MD}"


def _plain(value: Any) -> Any:
    return value.get_secret_value() if hasattr(value, "get_secret_value") else value


@pytest.mark.parametrize(("var", "field"), _fallback_rows())
def test_documented_fallback_loses_to_settings_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, var: str, field: str
) -> None:
    assert var in _PROBES, f"add a (file, env) probe for the new fallback row {var}"
    file_value, env_value = _PROBES[var]
    section, key = field.split(".")
    yaml_path = tmp_path / "settings.yaml"
    yaml_path.write_text(f"{section}:\n  {key}: {file_value}\n", encoding="utf-8")
    monkeypatch.setenv(var, env_value)

    settings = Settings.load_from_yaml(yaml_path)

    assert _plain(getattr(getattr(settings, section), key)) == file_value


def _environment_section() -> str:
    page = _CONFIGURATION_MD.read_text(encoding="utf-8")
    return page.split("### Any setting from the environment", 1)[1].split("\n### ", 1)[0]


def _environment_examples() -> list[tuple[str, str]]:
    return [(m["var"], m["value"].strip("'")) for m in _EXAMPLE.finditer(_environment_section())]


def _compose_examples() -> list[tuple[str, str]]:
    """The entries of the page's compose list, as compose reads them: the YAML text, split at ``=``."""
    block = _environment_section().split("```yaml\n", 1)[1].split("```", 1)[0]
    entries = [entry.partition("=") for entry in yaml.safe_load(block)["environment"]]
    return [(var, value) for var, _, value in entries]


def test_environment_examples_are_parsed() -> None:
    assert len(_environment_examples()) >= 5
    assert len(_compose_examples()) >= 2


@pytest.mark.parametrize(("var", "value"), [*_environment_examples(), *_compose_examples()])
def test_documented_environment_example_reaches_its_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, var: str, value: str
) -> None:
    monkeypatch.setenv(var, value)

    found: Any = Settings.load_from_yaml(tmp_path / "settings.yaml")
    for part in var.removeprefix("CHAOSCYPHER_").lower().split("__"):
        found = getattr(found, part)

    try:
        expected = json.loads(value.removeprefix("@json "))
    except json.JSONDecodeError:
        expected = value
    assert _plain(found) == expected


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("CHAOSCYPHER_GRAPH__INVERSE_RELATIONSHIP_MAP", '{"owns": "owned_by"}'),
        (
            "CHAOSCYPHER_LLM__OLLAMA_INSTANCES",
            '[{"id": "a", "name": "a", "base_url": "http://a:11434"}]',
        ),
        ("CHAOSCYPHER_LLM__OPENAI_API_KEY", "12345678"),
        ("CHAOSCYPHER_SECURITY__ALLOWED_HOSTS", "'[\"localhost\"]'"),
    ],
)
def test_the_page_warns_only_of_values_that_do_stop_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, var: str, value: str
) -> None:
    """When one of these begins to load, the page's warning about it goes."""
    monkeypatch.setenv(var, value)

    with pytest.raises(ConfigError):
        Settings.load_from_yaml(tmp_path / "settings.yaml")


def test_a_list_replaces_the_file_and_a_map_with_json_is_added_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text(
        "security:\n  allowed_hosts: [a.example]\n"
        "graph:\n  inverse_relationship_map: {owns: x, parent_of: child_of}\n"
        "llm:\n  openai_default_headers: {X-File: f}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CHAOSCYPHER_SECURITY__ALLOWED_HOSTS", '["localhost"]')
    monkeypatch.setenv("CHAOSCYPHER_GRAPH__INVERSE_RELATIONSHIP_MAP", '@json {"owns": "owned_by"}')
    monkeypatch.setenv("CHAOSCYPHER_LLM__OPENAI_DEFAULT_HEADERS", '{"X-Env": "e"}')
    monkeypatch.setenv("CHAOSCYPHER_LLM__OPENAI_API_KEY", '"12345678"')

    settings = Settings.load_from_yaml(path)

    assert settings.security.allowed_hosts == ["localhost"]
    assert settings.graph.inverse_relationship_map == {"owns": "owned_by", "parent_of": "child_of"}
    assert list(settings.llm.openai_default_headers) == ["X-Env"]
    assert _plain(settings.llm.openai_api_key) == "12345678"
