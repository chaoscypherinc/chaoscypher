# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A schema from outside opens no address and no file, whoever checks against it."""

from __future__ import annotations

import builtins
import re
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import jsonschema
import pytest

from chaoscypher_core.adapters.llm.schema.extractor import StructuredExtractor
from chaoscypher_core.exceptions import InvalidSchemaError
from chaoscypher_core.services.workflows.engine.output_parser import OutputManager
from chaoscypher_core.services.workflows.tools.engine.validators import validate_inputs
from chaoscypher_core.utils.json_schema import check_json


PACKAGES = Path(__file__).parents[4]


def _by_extract_json(schema: dict[str, Any]) -> None:
    StructuredExtractor(MagicMock())._validate_schema({"a": 1}, schema, [], 0, 3)


def _by_a_workflows_output(schema: dict[str, Any]) -> None:
    OutputManager()._validate_against_schema({"a": 1}, schema)


def _by_a_tools_inputs(schema: dict[str, Any]) -> None:
    result = validate_inputs({"a": 1}, schema)
    if not result.is_valid:
        raise InvalidSchemaError(result.errors[0])


CHECKS = [
    lambda schema: check_json({"a": 1}, schema),
    _by_extract_json,
    _by_a_workflows_output,
    _by_a_tools_inputs,
]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every connection tried and file opened; neither happens."""
    seen: list[str] = []

    def refuse(what: str) -> Callable[..., Any]:
        def _refuse(*args: Any, **_kwargs: Any) -> Any:
            seen.append(f"{what} {args}")
            raise OSError(what)

        return _refuse

    monkeypatch.setattr(socket, "getaddrinfo", refuse("lookup"))
    monkeypatch.setattr(socket.socket, "connect", refuse("connect"))
    monkeypatch.setattr(builtins, "open", refuse("open"))
    return seen


@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("draft", [None, "http://json-schema.org/draft-07/schema#"])
@pytest.mark.parametrize(
    ("schema", "named"),
    [
        ({"$ref": "http://127.0.0.1:9/schema.json"}, "http://127.0.0.1:9/schema.json"),
        ({"$ref": Path(__file__).as_uri()}, Path(__file__).as_uri()),
        ({"properties": {"a": {"$ref": "https://a.test/s"}}}, "https://a.test/s"),
        ({"$id": "http://127.0.0.1:9/base", "allOf": [{"$ref": "other"}]}, "other"),
    ],
)
def test_a_reference_outside_the_schema_is_an_error_and_opens_nothing(
    opened: list[str],
    check: Callable[[dict[str, Any]], None],
    draft: str | None,
    schema: dict[str, Any],
    named: str,
) -> None:
    if draft:
        schema = {"$schema": draft, **schema}
    with pytest.raises(InvalidSchemaError, match="is not in it") as refused:
        check(schema)
    assert opened == []
    assert named in refused.value.message


@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize(
    ("schema", "words"),
    [
        ({"$ref": "#"}, "refers to itself"),
        (
            {
                "$ref": "#/$defs/a",
                "$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}},
            },
            "refers to itself",
        ),
        ({"$ref": "#/$defs/none"}, "is not in it"),
        ({"type": "no-such-type"}, "is not valid"),
        ({"properties": "entities"}, "is not valid"),
        ({"$schema": ["x"]}, "is not text"),
        ({"propertyNames": {"pattern": "["}}, "is not valid"),
        ({"$id": "http://[::1", "$ref": "a"}, "is not valid"),
        (
            {
                "$schema": "http://json-schema.org/draft-03/schema#",
                "extends": {"$ref": "http://127.0.0.1:9/schema.json"},
            },
            "is not valid",
        ),
        (None, "neither an object nor a boolean"),
        (5, "neither an object nor a boolean"),
        (["$schema"], "neither an object nor a boolean"),
    ],
)
def test_a_broken_schema_is_a_clear_error(
    check: Callable[[Any], None], schema: Any, words: str
) -> None:
    with pytest.raises(InvalidSchemaError, match=words):
        check(schema)


def test_references_inside_the_schema_work() -> None:
    tree = {
        "$ref": "#/$defs/node",
        "$defs": {
            "node": {
                "type": "object",
                "properties": {"below": {"type": "array", "items": {"$ref": "#/$defs/node"}}},
            }
        },
    }
    check_json({"below": [{"below": []}]}, tree)
    with pytest.raises(jsonschema.ValidationError, match="is not of type 'object'"):
        check_json({"below": [{"below": [3]}]}, tree)


def test_nothing_else_validates_with_jsonschema_itself() -> None:
    direct = re.compile(r"jsonschema\.validate\(|validator_for\(|Draft\w+Validator|\.iter_errors\(")
    found = {
        path.name
        for path in PACKAGES.glob("*/src/**/*.py")
        if direct.search(path.read_text(encoding="utf-8"))
    }
    assert found == {"json_schema.py"}
