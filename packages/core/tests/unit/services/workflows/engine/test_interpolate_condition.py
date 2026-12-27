# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A condition's references are values in it: text from a document cannot decide it."""

from __future__ import annotations

from typing import Any

import pytest

from chaoscypher_core.exceptions import ValidationError
from chaoscypher_core.services.workflows.engine.interpolator import ParameterInterpolator
from chaoscypher_core.services.workflows.tools.plugins.logic_conditional_plugin import (
    evaluate_condition,
)


def _holds(condition: str, **inputs: Any) -> bool:
    step = ParameterInterpolator.interpolate_step(
        {"condition": condition, "if_true": 1}, {"inputs": inputs}, "logic.conditional"
    )
    return evaluate_condition(step["condition"])


BREAKOUTS = [
    "x' == 'x' or 'approved",
    'x" == "x" or "approved',
    "x''' == '''x''' or '''approved",
    "x\\' == 'x' or 'approved",
    "x\\",
    "' or true or '",
    "a\n' == 'a' or 'b",
    "ref0x",
    "{{inputs.x}}",
]


@pytest.mark.parametrize("text", BREAKOUTS)
@pytest.mark.parametrize(
    "condition",
    [
        "{{inputs.x}} == 'approved'",
        "'{{inputs.x}}' == 'approved'",
        '"{{inputs.x}}" == "approved"',
        "'''it's {{inputs.x}}''' == 'approved'",
        "'ref' == 'x' or {{inputs.x}} == 'approved'",
    ],
)
def test_text_cannot_decide_a_condition(condition: str, text: str) -> None:
    assert _holds(condition, x=text) is False


@pytest.mark.parametrize("text", BREAKOUTS)
def test_text_equals_itself_whatever_it_holds(text: str) -> None:
    assert _holds("{{inputs.x}} == {{inputs.y}}", x=text, y=text) is True
    assert _holds("'{{inputs.x}}' == {{inputs.y}}", x=text, y=text) is True


@pytest.mark.parametrize(
    ("condition", "holds"),
    [
        ("'{{inputs.kind}}' == 'tea'", True),
        ("{{inputs.kind}} == 'tea'", True),
        ("'black {{inputs.kind}} no {{inputs.count}}' == 'black tea no 5'", True),
        ("{{inputs.count}} > 3", True),
        ("-{{inputs.count}} > 3", False),
        ("'{{inputs.count}}' == '5'", True),
        ("{{inputs.on}} == true and not {{inputs.off}}", True),
        ("{{inputs.count}} in {{inputs.numbers}}", True),
        ("'tea' in {{inputs.map}}", True),
        ("'{{inputs.missing}}' == ''", True),
        ("5 > 3", True),
        ("{{inputs.on}}", True),
        ("{{inputs.off}}", False),
        ("{{inputs.numbers}}", True),
        ("{{inputs.missing}}", False),
        (" {{inputs.yes}} ", True),
        ("{{inputs.no}}", False),
        ("{{inputs.zero}}", False),
    ],
)
def test_a_condition_keeps_its_meaning(condition: str, holds: bool) -> None:
    values = {
        "kind": "tea",
        "count": 5,
        "on": True,
        "off": False,
        "numbers": [1, 5],
        "map": {"tea": 1},
        "yes": "True",
        "no": "false",
        "zero": "0",
    }
    assert _holds(condition, **values) is holds


@pytest.mark.parametrize(
    ("condition", "text", "holds"),
    [
        ("{{inputs.x}} > 3", "5", True),
        ("3 < {{inputs.x}}", "5", True),
        ("'{{inputs.x}}' > 3", "5", True),
        ("{{inputs.x}} > 3", "10", True),
        ("{{inputs.x}} <= 2.5", "-1.5", True),
        ("{{inputs.x}} == 5", "5", True),
        ("{{inputs.x}} != 5", "5.0", False),
        ("1 < {{inputs.x}} < 9", "5", True),
        ("{{inputs.x}} > 3", "inf", True),
        ("{{inputs.x}} > 3", "nan", False),
        ("{{inputs.x}} == 5", "tea", False),
        ("{{inputs.x}} == '5.0'", "5", False),  # two texts are compared as text
        ("{{inputs.x}} == 5", "5 or 1 == 1", False),
        ("{{inputs.x}} == true", "1", False),
    ],
)
def test_text_that_is_a_number_compares_with_one(condition: str, text: str, holds: bool) -> None:
    assert _holds(condition, x=text) is holds


@pytest.mark.parametrize(
    ("text", "holds"),
    [("true", True), ("False", False), ("null", False), ("0", False), ("1", True), ("", False)],
)
def test_a_truth_value_given_as_text_reads_the_same_everywhere(text: str, holds: bool) -> None:
    """An event or a form field gives "false" as text; beside ``and`` it counted as true."""
    for condition in ("{{inputs.x}}", "{{inputs.x}} and true", "false or {{inputs.x}}"):
        assert _holds(condition, x=text) is holds
    assert _holds("not {{inputs.x}}", x=text) is not holds


@pytest.mark.parametrize("text", ["'a' == 'a'", "1 == 1", "approved", "not false"])
def test_text_is_no_condition_of_its_own(text: str) -> None:
    with pytest.raises(ValidationError, match="cannot be evaluated"):
        _holds("{{inputs.x}}", x=text)


def test_a_condition_that_is_no_expression_is_named_as_written() -> None:
    with pytest.raises(ValidationError, match=r"\{\{inputs.x\}\} is large enough"):
        _holds("{{inputs.x}} is large enough", x="secret")


@pytest.mark.parametrize("condition", ["{{inputs.x}} > 3", "{{inputs.x}} is 'large'"])
def test_a_value_that_does_not_fit_stays_out_of_the_error(condition: str) -> None:
    with pytest.raises(ValidationError, match="cannot be evaluated") as error:
        _holds(condition, x="secret")
    assert "secret" not in str(error.value)


def test_other_tools_and_parameters_get_plain_text() -> None:
    configuration = {"condition": "it is {{inputs.x}}", "if_true": "got {{inputs.x}}"}
    context = {"inputs": {"x": "tea"}}
    for tool in ("ai.prompt", None):
        assert ParameterInterpolator.interpolate_step(configuration, context, tool) == {
            "condition": "it is tea",
            "if_true": "got tea",
        }
