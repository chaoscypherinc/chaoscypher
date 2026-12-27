# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Text is read and written as UTF-8 whatever the locale, in every package.

Without a named encoding Python takes the locale's: ASCII or Latin-1 on some servers, a Windows
code page. A file with an umlaut then fails to open or comes back wrong.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest


_ROOT = Path(__file__).resolve().parents[5]
_SOURCES = [_ROOT / "packages" / name / "src" for name in ("core", "cli", "cortex", "neuron")]

_FILE_CALLS = {"fdopen", "fileConfig", "read_text", "write_text", "TextIOWrapper", "FileHandler"}
"""Calls that take the locale's encoding unless they are told one."""
_TEXT_FLAGS = {"text", "universal_newlines"}
"""What makes a subprocess call decode its output."""
_LOCALE_READERS = {"getpreferredencoding", "getencoding"}
_ON_PURPOSE = {"chaoscypher_cortex/features/logs/service.py": 1}
"""The log viewer reads what the programs of this PC wrote in its locale."""


def _takes_the_locale(call: ast.Call) -> bool:
    """Whether ``call`` reads, writes or decodes text in the locale's encoding."""
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    options = {k.arg: k.value for k in call.keywords}
    if name in _LOCALE_READERS:
        return True
    named = options.get("encoding")
    if named is not None:
        return isinstance(named, ast.Constant) and named.value in (None, "locale")
    if any(ast.unparse(options[flag]) == "True" for flag in _TEXT_FLAGS & options.keys()):
        return True
    if name not in _FILE_CALLS or None in options:
        return False
    modes = [a.value for a in call.args[1:2] if isinstance(a, ast.Constant)]
    return not (name == "fdopen" and any("b" in str(mode) for mode in modes))


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("path.read_text()", True),
        ("path.read_text(encoding='utf-8')", False),
        ("path.write_text(text)", True),
        ("open(path, encoding='locale')", True),
        ("subprocess.run(argv, text=True)", True),
        ("subprocess.run(argv, text=True, encoding='utf-8')", False),
        ("subprocess.run(argv)", False),
        ("Document(text=body)", False),
        ("os.fdopen(fd, 'w')", True),
        ("os.fdopen(fd, 'wb')", False),
        ("fileConfig(name)", True),
        ("locale.getpreferredencoding(False)", True),
    ],
)
def test_the_scan_knows_a_call_that_takes_the_locale(code: str, expected: bool) -> None:
    call = ast.parse(code, mode="eval").body
    assert isinstance(call, ast.Call)
    assert _takes_the_locale(call) is expected


def test_no_package_reads_or_writes_text_in_the_locale() -> None:
    found: dict[str, list[int]] = {}
    for source in _SOURCES:
        for path in sorted(source.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            lines = [
                node.lineno
                for node in ast.walk(tree)
                if isinstance(node, ast.Call) and _takes_the_locale(node)
            ]
            if lines:
                found[path.relative_to(source).as_posix()] = lines
    assert {name: len(lines) for name, lines in found.items()} == _ON_PURPOSE, found


def test_no_package_opens_a_file_without_naming_the_encoding() -> None:
    """Ruff's own rule for ``open``: it tells ``Path.open`` from ``Image.open`` by the type."""
    done = subprocess.run(  # noqa: S603 - this interpreter's ruff, on our own sources
        [
            *(sys.executable, "-m", "ruff", "check", "--preview", "--select", "PLW1514"),
            *("--output-format", "json", "--no-cache", *map(str, _SOURCES)),
        ],
        capture_output=True,
        encoding="utf-8",
        check=False,
        cwd=_ROOT,
    )
    assert done.returncode in (0, 1), done.stderr
    assert [f"{hit['filename']}:{hit['location']['row']}" for hit in json.loads(done.stdout)] == []


def test_what_alembic_reads_is_plain_ascii() -> None:
    """Alembic opens its ``.ini`` with ``encoding="locale"``: no other character is safe there."""
    files = [
        path
        for source in _SOURCES
        for pattern in ("*.ini", "*.cfg", "*.mako")
        for path in source.rglob(pattern)
    ]
    assert "alembic.ini" in {path.name for path in files}
    assert [str(path) for path in files if not path.read_bytes().isascii()] == []
