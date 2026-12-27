# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Parameter Interpolation Engine.

Interpolates template variables in workflow parameters.
Supports nested dictionaries, lists, and dot-notation path resolution.
"""

import ast
import re
from typing import Any

from chaoscypher_core.exceptions import ValidationError


# A reference: a dotted path in double braces.
_REFERENCE = re.compile(r"\{\{([^}]+)\}\}")

# The one tool that reads text as an expression, and its input that holds it.
_CONDITIONAL_TOOL = "logic.conditional"
_CONDITION = "condition"


class ParameterInterpolator:
    """Interpolates workflow parameters with context variables.

    Supports:
    - {{inputs.var_name}} - Access workflow inputs
    - {{steps.step_id.output.field}} - Access step outputs
    - {{steps.step_id.field}} - Direct step output access
    - Nested dictionaries and lists
    - Type-preserving interpolation
    """

    @staticmethod
    def interpolate_parameters(parameters: Any, context: dict[str, Any]) -> Any:
        """Interpolate parameters with context variables.

        Args:
            parameters: Parameter dictionary
            context: Execution context (inputs, step outputs, etc.)

        Returns:
            Interpolated parameters with resolved values

        Example:
            >>> context = {"inputs": {"name": "Alice"}, "steps": {"step1": {"age": 30}}}
            >>> params = {"greeting": "Hello {{inputs.name}}", "age": "{{steps.step1.age}}"}
            >>> interpolate_parameters(params, context)
            {'greeting': 'Hello Alice', 'age': 30}

        """
        if not isinstance(parameters, dict):
            return parameters

        result = {}

        for key, value in parameters.items():
            result[key] = ParameterInterpolator._interpolate_value(value, context)

        return result

    @staticmethod
    def _interpolate_value(value: Any, context: dict[str, Any]) -> Any:
        """Interpolate a single value of any shape (str, dict, list, scalar)."""
        if isinstance(value, str):
            return ParameterInterpolator._interpolate_string(value, context)
        if isinstance(value, dict):
            return ParameterInterpolator.interpolate_parameters(value, context)
        if isinstance(value, list):
            # Recurse so dicts and lists nested inside lists are interpolated too
            return [ParameterInterpolator._interpolate_value(item, context) for item in value]
        return value

    @staticmethod
    def _interpolate_string(value: str, context: dict[str, Any]) -> Any:
        """Interpolate a string value with context variables.

        Preserves type if entire string is a single reference.
        Does string replacement for mixed content.

        Args:
            value: String to interpolate
            context: Execution context

        Returns:
            Interpolated value (might not be a string if entire value is a reference)

        Example:
            >>> context = {"inputs": {"count": 5}}
            >>> _interpolate_string("{{inputs.count}}", context)
            5  # Returns integer
            >>> _interpolate_string("Count: {{inputs.count}}", context)
            "Count: 5"  # Returns string

        """
        # Check if entire string is a single interpolation
        match = _REFERENCE.fullmatch(value)
        if match:
            # Return the actual value (preserving type)
            path = match.group(1).strip()
            return ParameterInterpolator._resolve_path(path, context)

        # Multiple interpolations or mixed content - string replacement
        def replace_match(match: re.Match[str]) -> str:
            path = match.group(1).strip()
            resolved = ParameterInterpolator._resolve_path(path, context)
            return str(resolved) if resolved is not None else ""

        return _REFERENCE.sub(replace_match, value)

    @staticmethod
    def interpolate_step(
        configuration: dict[str, Any], context: dict[str, Any], system_tool_id: str | None
    ) -> dict[str, Any]:
        """Interpolate a step's configuration for the tool it runs.

        Args:
            configuration: The step's parameters
            context: Execution context (inputs, step outputs, etc.)
            system_tool_id: The tool the step runs; for a user tool the one it wraps

        Returns:
            The parameters. A condition's references are values in it, never text
            that could change what it compares (:meth:`interpolate_condition`).

        Raises:
            ValidationError: The condition cannot be read.

        """
        result: dict[str, Any] = ParameterInterpolator.interpolate_parameters(
            configuration, context
        )
        if system_tool_id == _CONDITIONAL_TOOL and isinstance(configuration.get(_CONDITION), str):
            result[_CONDITION] = ParameterInterpolator.interpolate_condition(
                configuration[_CONDITION], context
            )
        return result

    @staticmethod
    def interpolate_condition(condition: str, context: dict[str, Any]) -> Any:
        """Put a condition's references in as literals.

        The condition is parsed as its author wrote it, and the values go into the
        parsed form: text from a document cannot add a comparison, whatever
        quotes it holds. A reference inside quotes is part of that text.

        Args:
            condition: The condition as written in the step
            context: Execution context

        Returns:
            The value itself when the condition is one reference, else the condition's text

        Raises:
            ValidationError: The condition is no expression, or it is one reference
                to text that is neither true, false, a number nor empty.

        """
        text = condition.strip()
        whole = _REFERENCE.fullmatch(text)
        if whole:
            return _whole_condition(
                ParameterInterpolator._resolve_path(whole.group(1).strip(), context), condition
            )

        mark = "ref"
        while mark in text:
            mark += "_"
        values: dict[str, Any] = {}

        def _placeholder(match: re.Match[str]) -> str:
            name = f"{mark}{len(values)}x"
            values[name] = ParameterInterpolator._resolve_path(match.group(1).strip(), context)
            return name

        marked = _REFERENCE.sub(_placeholder, text)
        if not values:
            return condition
        try:
            return ast.unparse(_References(values).visit(ast.parse(marked, mode="eval")))
        except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
            raise _unreadable(condition) from error

    @staticmethod
    def _resolve_path(path: str, context: dict[str, Any]) -> Any:
        """Resolve a dot-notation path in context.

        Supports:
        - Dictionary key access: inputs.file_path
        - Nested access: steps.step_1.output.result
        - List indexing: items.0.name

        Args:
            path: Dot-notation path
            context: Execution context

        Returns:
            Resolved value or None if path doesn't exist

        Example:
            >>> context = {"steps": {"step_1": {"output": {"nodes": [1, 2, 3]}}}}
            >>> _resolve_path("steps.step_1.output.nodes.0", context)
            1

        """
        parts = path.split(".")
        current: Any = context

        for part in parts:
            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list) and part.isdigit():
                idx = int(part)
                current = current[idx] if 0 <= idx < len(current) else None
            else:
                return None

            if current is None:
                return None

        return current


class _References(ast.NodeTransformer):
    """Puts the values of a condition's references in the place of their marks."""

    def __init__(self, values: dict[str, Any]) -> None:
        """Take each mark's value."""
        self._values = values
        self._marks = re.compile("|".join(values))

    def visit_Name(self, node: ast.Name) -> ast.expr:
        """A reference on its own: its value as a literal."""
        if node.id not in self._values:
            return node
        return ast.parse(repr(self._values[node.id]), mode="eval").body

    def visit_Constant(self, node: ast.Constant) -> ast.expr:
        """References inside quotes: part of the text there."""
        if not isinstance(node.value, str):
            return node

        def _text(match: re.Match[str]) -> str:
            value = self._values[match.group()]
            return "" if value is None else str(value)

        return ast.Constant(self._marks.sub(_text, node.value))


def _whole_condition(value: Any, condition: str) -> Any:
    """The value of a condition that is one reference; free text cannot decide it."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.lower() in ("", "none", "null", "true", "false"):
        return text
    try:
        float(text)
    except ValueError:
        raise _unreadable(condition) from None
    return text


def _unreadable(condition: str) -> ValidationError:
    """The error for a condition, quoting it as its author wrote it."""
    msg = (
        f"The condition cannot be evaluated: {condition[:200]!r}. Compare values, with text in "
        "quotes, as in {{inputs.count}} > 3 or {{inputs.kind}} == 'tea'."
    )
    return ValidationError(msg, field=_CONDITION)
