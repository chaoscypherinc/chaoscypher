# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""No log call, at any level, carries what a person or a document said: sizes only.

Logs are shared to get help. A debug line used to hold whole prompts, chat
messages, search queries, entity names and model answers.

This is an allow-list. A field passes when its value is a measure (``len(...)``, a
comparison), when its name is one the memory filter trusts
(:mod:`chaoscypher_core.utils.logging.privacy`), or when someone read it and listed it
in ``reviewed_log_fields.py``. A new field fails until then.

What it does not cover: the message of an exception (``error=str(exc)``) can quote what
the failing code was given, and paths, web addresses and the names of workflows,
triggers, templates and tags are logged on purpose, to say which one failed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from chaoscypher_core.utils.logging.privacy import SAFE_KEYS, SAFE_SUFFIXES
from tests.unit.reviewed_log_fields import REVIEWED_CALLS, REVIEWED_KEYS, REVIEWED_SPREADS


PACKAGES = Path(__file__).resolve().parents[3]
LEVELS = {"debug", "info", "warning", "error", "exception", "critical", "log"}
MEASURES = {"len", "bool", "type", "int", "float", "round", "sum", "isinstance", "any", "all"}
MEASURES |= {"message_chars"}
# A part of a text, or a whole structure as one: never fine by its name alone.
PIECE = re.compile(r"\[[^\[\]]*:[^\[\]]*\]|\bdumps\(|\b_truncate\(|\brepr\(|\bmodel_dump\(")


def _is_measure(value: ast.expr) -> bool:
    """Whether ``value`` can only be a fixed text, a number or a flag."""
    if isinstance(value, ast.Constant | ast.Compare):
        return True
    if isinstance(value, ast.IfExp):
        return _is_measure(value.body) and _is_measure(value.orelse)
    if isinstance(value, ast.UnaryOp):
        return isinstance(value.op, ast.Not) or _is_measure(value.operand)
    if isinstance(value, ast.BinOp):
        arithmetic = isinstance(value.op, ast.Sub | ast.Div)
        return arithmetic or (_is_measure(value.left) and _is_measure(value.right))
    if isinstance(value, ast.Call):
        return isinstance(value.func, ast.Name) and value.func.id in MEASURES
    return isinstance(value, ast.Attribute) and value.attr == "__name__"


def _log_calls(source: str) -> Iterator[ast.Call]:
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in LEVELS
            and re.search(r"(logger|log)(\.bind\(.*\))?$", ast.unparse(node.func.value))
        ):
            yield node


def _unreviewed(source: str) -> list[tuple[int, str, str]]:
    """``(line, event, field)`` of every log argument nobody has said is fine."""
    found = []
    for call in _log_calls(source):
        first = call.args[0] if call.args else None
        event = first.value if isinstance(first, ast.Constant) else "?"
        found += [(call.lineno, str(event), ast.unparse(arg)) for arg in call.args[1:]]
        if isinstance(first, ast.JoinedStr):
            found.append((call.lineno, "?", ast.unparse(first)))
        for keyword in call.keywords:
            value = ast.unparse(keyword.value)
            if keyword.arg is None:
                if (event, value) not in REVIEWED_SPREADS:
                    found.append((call.lineno, str(event), f"**{value}"))
                continue
            known = (
                keyword.arg in SAFE_KEYS
                or keyword.arg in REVIEWED_KEYS
                or keyword.arg.endswith(SAFE_SUFFIXES)
            ) and not PIECE.search(value)
            if not (known or _is_measure(keyword.value) or (event, keyword.arg) in REVIEWED_CALLS):
                found.append((call.lineno, str(event), keyword.arg))
    return found


@pytest.mark.parametrize("package", ["core", "cortex", "neuron", "cli"])
def test_no_log_call_carries_text(package: str) -> None:
    """Log a length, a count or an index instead of the text itself."""
    root = PACKAGES / package / "src"
    if not root.exists():
        pytest.skip(f"{package} is not in this checkout")
    offenders = [
        f"{path.relative_to(PACKAGES)}:{line} {event} {field}"
        for path in sorted(root.rglob("*.py"))
        for line, event, field in _unreviewed(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize(
    "call",
    [
        'logger.debug("sent", messages=messages)',
        'logger.debug("sent", a_field_nobody_has_seen=value)',
        'logger.debug("sent", status=answer[:100])',
        'logger.debug("sent", status=json.dumps(answer))',
        'logger.debug("sent", **message)',
        'logger.debug("sent %s", message)',
        'logger.debug(f"sent {message}")',
        'self.logger.info("sent", title=title)',
        'logger.bind(chat_id=chat_id).info("sent", query=query)',
    ],
)
def test_the_check_sees_text(call: str) -> None:
    """The scan itself works: each way of logging a text is found."""
    assert len(_unreviewed(call)) == 1


def test_the_check_lets_a_measure_through() -> None:
    """Lengths, flags, fixed words and ids are what a log is for."""
    call = 'logger.debug("sent", content=len(content), found=x is None, chat_id=chat_id, why="new")'
    assert _unreviewed(call) == []


def test_the_reviewed_list_names_only_what_is_logged() -> None:
    """An entry whose call is gone would let a later one through unread."""
    events: set[tuple[str, str]] = set()
    for package in ("core", "cortex", "neuron", "cli"):
        root = PACKAGES / package / "src"
        if not root.exists():
            pytest.skip(f"{package} is not in this checkout")
        for path in root.rglob("*.py"):
            for call in _log_calls(path.read_text(encoding="utf-8")):
                first = call.args[0] if call.args else None
                event = str(first.value) if isinstance(first, ast.Constant) else "?"
                events |= {(event, k.arg or ast.unparse(k.value)) for k in call.keywords}
    assert not (REVIEWED_CALLS | REVIEWED_SPREADS) - events
    assert not REVIEWED_KEYS - {field for _event, field in events}
