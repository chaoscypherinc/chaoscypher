# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The one rule for a database name, which every path helper joins as a folder name."""

from __future__ import annotations


MAX_DATABASE_NAME_LENGTH = 64


def is_valid_database_name(name: str) -> bool:
    """Whether ``name`` is non-empty, short enough, and only letters, digits, ``_`` and ``-``.

    Letters and digits of any script count, so every reader accepts every name
    ``DatabaseRepository.create_database`` does, and none lets a path form through.
    """
    return (
        0 < len(name) <= MAX_DATABASE_NAME_LENGTH
        and name.replace("_", "").replace("-", "").isalnum()
    )


__all__ = ["MAX_DATABASE_NAME_LENGTH", "is_valid_database_name"]
