# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The ``--property`` and ``--json-props`` options of ``node create`` and ``link create``."""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

from rich.markup import escape

from chaoscypher_cli.utils.console import print_caught_error


if TYPE_CHECKING:
    from collections.abc import Sequence

    from rich.console import Console


def parse_properties(
    pairs: Sequence[str], json_props: str | None, console: Console
) -> dict[str, Any]:
    """The properties the two options name, JSON last; a bad one is printed and exits 1."""
    properties: dict[str, Any] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        if not separator:
            console.print(f"[red]Invalid property format:[/red] {escape(pair)}")
            console.print("  Use: --property key=value")
            sys.exit(1)
        properties[key] = value
    if json_props:
        try:
            parsed = json.loads(json_props)
        except json.JSONDecodeError as e:
            print_caught_error(e, label="Invalid JSON", console=console)
            sys.exit(1)
        if not isinstance(parsed, dict):
            console.print("[red]Invalid JSON:[/red] --json-props takes an object of properties")
            sys.exit(1)
        properties.update(parsed)
    return properties
