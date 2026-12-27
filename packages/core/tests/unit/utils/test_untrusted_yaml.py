# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""YAML out of an uploaded file may not grow into far more than was written."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import chaoscypher_core
from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.utils.untrusted_yaml import load_untrusted_yaml


def _bomb(levels: int = 9) -> str:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for n in range(1, levels):
        lines.append(f"a{n}: &a{n} [{', '.join([f'*a{n - 1}'] * 10)}]")
    return "\n".join(lines)


def test_nested_aliases_are_refused() -> None:
    with pytest.raises(ValidationError, match="aliases"):
        load_untrusted_yaml(_bomb())


def test_nested_merge_keys_are_refused() -> None:
    lines = ["a0: &a0 {k: v}"]
    lines += [f"a{n}: &a{n} {{<<: [{', '.join([f'*a{n - 1}'] * 10)}]}}" for n in range(1, 9)]
    with pytest.raises(ValidationError, match="aliases"):
        load_untrusted_yaml("\n".join(lines))


def test_a_long_text_repeated_by_alias_is_refused() -> None:
    text = f"t: &t {'x' * 100_000}\nl: [{', '.join(['*t'] * 5_000)}]"
    with pytest.raises(ValidationError, match="aliases"):
        load_untrusted_yaml(text)


def test_an_alias_to_its_own_parent_is_refused() -> None:
    with pytest.raises(ValidationError, match="itself"):
        load_untrusted_yaml("a: &a [*a]")


def test_ordinary_aliases_and_merges_load() -> None:
    text = "base: &b {limit: 10}\none: {<<: *b, page: 1}\ntwo: *b\n"
    assert load_untrusted_yaml(text) == {
        "base": {"limit": 10},
        "one": {"limit": 10, "page": 1},
        "two": {"limit": 10},
    }


@pytest.mark.parametrize("text", ["", "# only a comment"])
def test_nothing_loads_as_nothing(text: str) -> None:
    assert load_untrusted_yaml(text) is None


def test_every_yaml_a_source_brings_goes_through_it() -> None:
    sources = Path(chaoscypher_core.__file__).parent / "services" / "sources"
    direct = [
        str(path.relative_to(sources))
        for path in sources.rglob("*.py")
        if re.search(r"\byaml\.(safe_|full_|unsafe_)?load", path.read_text(encoding="utf-8"))
    ]
    assert direct == []
