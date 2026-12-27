# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Case-insensitive "contains" filters over text columns, for every script.

SQLite's ``LIKE`` (and so ``ilike``) folds ASCII letters only: ``über`` did not
find ``Über``, and no lower-case Cyrillic or Greek search found a capitalised
title. It also reads ``%`` and ``_`` in the user's words as wildcards. The
filters here compare folded text literally instead.
"""

from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING, Any

from sqlalchemy import func


if TYPE_CHECKING:
    from sqlite3 import Connection

    from sqlalchemy.sql.elements import ColumnElement


_FOLD_FUNCTION = "text_fold"


def fold_text(value: Any) -> Any:
    """Fold ``value`` for comparison: composed accents, no case. Non-text passes through."""
    if not isinstance(value, str):
        return value
    # NFC: a file name from macOS spells "ü" as "u" plus a combining mark.
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())


def register_text_functions(connection: Connection) -> None:
    """Make the fold available to SQL on ``connection`` (called for every new one)."""
    connection.create_function(_FOLD_FUNCTION, 1, fold_text, deterministic=True)


def contains_text(column: Any, search: str) -> ColumnElement[bool]:
    r"""Condition: ``column`` contains ``search``, ignoring case in every script.

    ``search`` is matched as written: ``%``, ``_`` and ``\`` are ordinary
    characters, because this is ``instr`` and not ``LIKE``.

    Args:
        column: The text column to search.
        search: The user's words.
    """
    return func.instr(func.text_fold(column), fold_text(search)) > 0


__all__ = ["contains_text", "fold_text", "register_text_functions"]
