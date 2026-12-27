# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``load_yaml`` gives what ``yaml.safe_load`` gives, and refuses what it refuses."""

from __future__ import annotations

import pytest
import yaml

from chaoscypher_core.testing.repo_files import repo_root
from chaoscypher_core.utils.fast_yaml import load_yaml


_SHIPPED = sorted((repo_root() / "packages").glob("c*/src/**/benchmark/data/**/*.yaml"))


def test_every_shipped_benchmark_file_reads_the_same() -> None:
    assert {"queries.yaml", "manifest.yaml", "A_format.yaml"} <= {p.name for p in _SHIPPED}
    for path in _SHIPPED:
        text = path.read_text(encoding="utf-8")
        assert repr(load_yaml(text)) == repr(yaml.safe_load(text)), path


def test_values_are_typed_as_by_the_other_parser() -> None:
    text = (
        'a: yes\nb: 1_000\nc: 2026-12-24\nd: "1"\ne: ~\nf: [1.5, .inf, 0o7, 010]\ng: &x é\nh: *x\n'
    )
    assert repr(load_yaml(text)) == repr(yaml.safe_load(text))


@pytest.mark.parametrize("text", ["!!python/object/apply:os.getcwd []", "a: [", "a: 1\n b: 2"])
def test_code_and_broken_text_are_refused(text: str) -> None:
    with pytest.raises(yaml.YAMLError):
        load_yaml(text)
