# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Check a value against a JSON Schema that a workflow, a plugin or a package brings.

``jsonschema.validate`` opens a ``$ref`` it does not find in the schema itself,
over the network or from this computer's files. A schema is outside text, so
nothing here ever does: such a reference is an error. Every check goes through
:func:`check_json`.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import jsonschema
from referencing import Registry
from referencing.exceptions import Unresolvable

from chaoscypher_core.exceptions import InvalidSchemaError


if TYPE_CHECKING:
    from collections.abc import Iterator

    from jsonschema.protocols import Validator


def check_json(instance: Any, schema: Any) -> None:
    """Raise unless ``instance`` fits ``schema``.

    Args:
        instance: The value to check.
        schema: A JSON Schema; its ``$schema`` picks the draft, the newest without one.

    Raises:
        jsonschema.ValidationError: ``instance`` does not fit; the most telling mismatch.
        InvalidSchemaError: ``schema`` itself is at fault: not a schema, a reference to
            something outside it, or one that leads back to itself without end.
    """
    validator = check_schema(schema)
    with _faults_of_the_schema():
        mismatch = jsonschema.exceptions.best_match(
            validator(schema, registry=Registry()).iter_errors(instance)
        )
    if mismatch is not None:
        raise mismatch


def check_schema(schema: Any) -> type[Validator]:
    """Raise unless ``schema`` is a JSON Schema; return the validator for its draft.

    References are followed only against a value, so a bad one shows in :func:`check_json`.

    Args:
        schema: What should be a JSON Schema.

    Raises:
        InvalidSchemaError: It is not one.
    """
    if not isinstance(schema, (dict, bool)):
        msg = "The JSON schema is not valid: it is neither an object nor a boolean"
        raise InvalidSchemaError(msg)
    if isinstance(schema, dict) and not isinstance(schema.get("$schema", ""), str):
        msg = "The JSON schema is not valid: $schema is not text"
        raise InvalidSchemaError(msg)
    with _faults_of_the_schema():
        validator: type[Validator] = jsonschema.validators.validator_for(schema)
        validator.check_schema(schema)
    return validator


@contextmanager
def _faults_of_the_schema() -> Iterator[None]:
    """Turn everything ``jsonschema`` raises over a schema into InvalidSchemaError."""
    try:
        yield
    except jsonschema.SchemaError as fault:
        msg = f"The JSON schema is not valid: {fault.message}"
        raise InvalidSchemaError(msg) from fault
    except Unresolvable as fault:
        msg = (
            f"The JSON schema refers to '{fault.ref}', which is not in it. "
            "Web addresses and files are never opened: put the definition under $defs."
        )
        raise InvalidSchemaError(msg) from fault
    except RecursionError as fault:
        msg = "The JSON schema refers to itself without end, or is nested too deeply"
        raise InvalidSchemaError(msg) from fault
    except (ValueError, TypeError, AttributeError, KeyError) as fault:
        # Such as an $id that is no address, or a keyword an old draft reads differently.
        msg = f"The JSON schema is not valid: {fault}"
        raise InvalidSchemaError(msg) from fault


__all__ = ["check_json", "check_schema"]
