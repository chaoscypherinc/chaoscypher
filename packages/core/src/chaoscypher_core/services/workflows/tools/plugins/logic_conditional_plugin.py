# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Conditional Plugin - Conditional branching logic.

Evaluates conditions and returns different values based on result.
Supports boolean expressions with safe evaluation.

Extracted from executors/logic_executor.py and converted to plugin architecture.
"""

import ast
import contextlib
import operator
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import ValidationError


if TYPE_CHECKING:
    from chaoscypher_core.services.workflows.tools.plugins import ToolExecutionContext

logger = structlog.get_logger(__name__)

_COMPARE = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda left, right: left in right,
    ast.NotIn: lambda left, right: left not in right,
}

# Text that counts as false, in any case.
_FALSE_TEXT = frozenset({"", "none", "null", "false"})


def _is_number(value: Any) -> bool:
    """Whether it is a number; true and false are not."""
    return isinstance(value, int | float) and not isinstance(value, bool)


def _as_number(value: Any) -> Any:
    """Text that is wholly a number, as that number; anything else as it is."""
    if isinstance(value, str):
        for kind in (int, float):
            with contextlib.suppress(ValueError):
                return kind(value)
    return value


def _holds(value: Any) -> bool:
    """What a value counts for, in every place of a condition that asks for a truth value.

    Text that stands for false, for nothing or for zero counts as that, not as
    text that is there.
    """
    if isinstance(value, str):
        value = "" if value.strip().lower() in _FALSE_TEXT else _as_number(value)
    return bool(value)


def _compare(op: ast.cmpop, left: Any, right: Any) -> bool:
    """One comparison. Beside a number, text that holds a number counts as one."""
    if not isinstance(op, ast.In | ast.NotIn):
        if _is_number(left):
            right = _as_number(right)
        elif _is_number(right):
            left = _as_number(left)
    return bool(_COMPARE[type(op)](left, right))


def _is_old_rules(condition: Any) -> bool:
    """Whether it is what the builder's rule editor saved until 0.8.0.

    One rule is ``{"field", "operator", "value"}``, several are ``{"and": [...]}``
    or ``{"or": [...]}``.
    """
    return isinstance(condition, dict) and (
        {"field", "operator"} <= condition.keys() or condition.keys() in ({"and"}, {"or"})
    )


def evaluate_condition(condition: Any) -> bool:
    """Whether a step's condition holds.

    Text is read as an expression of literals: comparisons (``5 > 3``,
    ``'tea' == 'tea'``, ``2 in [1, 2]``) joined with ``and``, ``or`` and
    ``not``; ``true`` and ``false`` in any case. Text that is wholly a number
    is one beside a number (``'5' > 3``). Text that holds a truth value or
    a number counts as that, alone and beside ``and``, ``or`` and ``not``
    (``'false' or '0'`` is false); empty text is false. Any other value
    counts by its truth. Nothing is executed.

    Raises:
        ValidationError: The text is no such expression, or the condition is
            the rules an older builder saved, which no version evaluated.

    """
    if _is_old_rules(condition):
        msg = (
            "This condition was saved as rules by an older version and cannot be evaluated. "
            "Write it as text, as in {{steps.<step id>.count}} > 3 or {{inputs.kind}} == 'tea'."
        )
        raise ValidationError(msg, field="condition")
    if not isinstance(condition, str):
        return bool(condition)
    text = condition.strip()
    if text.lower() in _FALSE_TEXT:
        return False
    if text.lower() == "true":
        return True
    try:
        return _holds(_value(ast.parse(text, mode="eval").body))
    except (KeyError, ValueError, SyntaxError, TypeError, RecursionError, MemoryError) as error:
        msg = (
            "The condition cannot be evaluated. Compare values of one type, with text in quotes, "
            "as in 5 > 3 or 'tea' == 'tea'."
        )
        raise ValidationError(msg, field="condition") from error


def _value(node: ast.expr) -> Any:
    """The value of one node of a condition; KeyError or ValueError on anything but the grammar above."""
    if isinstance(node, ast.BoolOp):
        values = (_holds(_value(value)) for value in node.values)
        return all(values) if isinstance(node.op, ast.And) else any(values)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _holds(_value(node.operand))
    if isinstance(node, ast.Name) and node.id.lower() in ("true", "false"):
        return node.id.lower() == "true"
    if isinstance(node, ast.Compare):
        left = _value(node.left)
        for op, right_node in zip(node.ops, node.comparators, strict=True):
            right = _value(right_node)
            if not _compare(op, left, right):
                return False
            left = right
        return True
    return ast.literal_eval(node)


class ConditionalPlugin:
    """Conditional tool plugin.

    Evaluate conditional expressions and return different values based
    on true/false result (:func:`evaluate_condition`).
    """

    @property
    def tool_id(self) -> str:
        """Stub implementation - not yet implemented."""
        return "logic.conditional"

    @property
    def category(self) -> str:
        """Stub implementation - not yet implemented."""
        return "logic"

    @property
    def icon(self) -> str:
        """MUI icon name for UI display."""
        return "CallSplit"

    @property
    def name(self) -> str:
        """Stub implementation - not yet implemented."""
        return "Conditional"

    @property
    def description(self) -> str:
        """Stub implementation - not yet implemented."""
        return "Evaluate condition and return value based on true/false result"

    @property
    def input_schema(self) -> dict[str, Any]:
        """Stub implementation - not yet implemented."""
        return {
            "type": "object",
            "properties": {
                "condition": {
                    "description": "Condition to evaluate: true or false, or a comparison such as 5 > 3 "
                    "or 'tea' == 'tea' (text in quotes; and, or, not)",
                },
                "if_true": {"description": "Value to return if condition is true"},
                "if_false": {"description": "Value to return if condition is false"},
            },
            "required": ["condition", "if_true"],
        }

    @property
    def output_schema(self) -> dict[str, Any]:
        """Output schema for Conditional tool."""
        return {
            "type": "object",
            "properties": {
                "result": {
                    "description": "Value from if_true or if_false based on condition",
                },
                "branch_taken": {
                    "type": "string",
                    "enum": ["true", "false"],
                    "description": "Which branch was taken",
                },
                "condition_value": {
                    "type": "boolean",
                    "description": "The evaluated condition result",
                },
            },
            "required": ["result", "branch_taken", "condition_value"],
        }

    async def execute(
        self, inputs: dict[str, Any], context: ToolExecutionContext
    ) -> dict[str, Any]:
        """Evaluate conditional and return appropriate value.

        Args:
            inputs: Tool inputs (condition, if_true, if_false)
            context: Execution context

        Returns:
            Dictionary with result, branch taken, and condition value

        Raises:
            ValidationError: The condition cannot be evaluated.

        """
        condition = inputs["condition"]
        if_true = inputs["if_true"]
        if_false = inputs.get("if_false")

        result = evaluate_condition(condition)

        branch_taken = "true" if result else "false"
        output = if_true if result else if_false

        # Log the decision for debugging
        logger.info(
            "conditional_evaluated",
            condition_result=bool(result),
            branch_taken=branch_taken,
        )

        return {"result": output, "branch_taken": branch_taken, "condition_value": result}


__all__ = ["ConditionalPlugin"]
