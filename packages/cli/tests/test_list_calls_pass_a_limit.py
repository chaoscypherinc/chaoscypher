# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Every CLI ``list_files(`` / ``list_chunks(`` call states its ``limit``.

Both adapter methods default to ``limit=100`` as a SQL LIMIT, so a call that leaves it
out and then filters or counts in Python silently sees only the newest 100 rows
(``source confirm --all`` and the ``source add --resume`` picker did, hunt queue
2026-12-16). Pass ``SOURCE_FETCH_LIMIT`` for a whole-set read or the user's page size,
or add the call here with the reason the default is right.
"""

from __future__ import annotations

import ast
from pathlib import Path


CLI_SRC = Path(__file__).resolve().parents[1] / "src" / "chaoscypher_cli"
CAPPED = {"list_files", "list_chunks"}
# (path relative to chaoscypher_cli, method) -> why the adapter default is right there.
ALLOWED = {
    ("commands/chat.py", "list_chunks"): "reads the first five chunks only",
}


def _unbounded_calls() -> list[tuple[str, int, str]]:
    found = []
    for path in sorted(CLI_SRC.rglob("*.py")):
        rel = path.relative_to(CLI_SRC).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr not in CAPPED or (rel, node.func.attr) in ALLOWED:
                continue
            # ``**kwargs`` is a deliberate pass-through (``source list`` forwards --limit).
            if any(kw.arg in ("limit", None) for kw in node.keywords):
                continue
            found.append((rel, node.lineno, node.func.attr))
    return found


def test_every_list_call_states_its_limit() -> None:
    assert _unbounded_calls() == []


def test_the_scan_sees_the_calls() -> None:
    """The guard would pass vacuously if the walk found no calls at all."""
    seen = {
        (path.relative_to(CLI_SRC).as_posix(), node.func.attr)
        for path in CLI_SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in CAPPED
    }
    assert ("commands/source/confirm.py", "list_files") in seen
    assert set(ALLOWED) <= seen
