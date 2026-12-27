# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What the terminal shows of a tool call's text, by the web dialog's own sample table."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from chaoscypher_cli.utils.console import visible_json, visible_text


# The table the web dialog's rule (visibleText.ts) pins too: both sides read this one file.
_SAMPLES = json.loads(
    (
        Path(__file__).resolve().parents[3]
        / "packages/interface/src/utils/__tests__/visibleText.samples.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize(("case", "text", "shown"), _SAMPLES["text"])
def test_visible_text(case: str, text: str, shown: str) -> None:
    assert visible_text(text) == shown


@pytest.mark.parametrize(("case", "value", "shown"), _SAMPLES["json"])
def test_visible_json(case: str, value: str, shown: str) -> None:
    assert visible_json(value) == shown


def test_nothing_is_cut() -> None:
    shown = visible_text("a" + "\u0301" * 200_000 + "b" * 100_000)
    assert shown == "a" + "\u0301" * 4 + "\\u0301" * 199_996 + "b" * 100_000
