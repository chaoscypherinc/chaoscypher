# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Make a name from outside safe to show a model: one line, no fence, no flood.

Titles, summaries, tags and entity names come from whoever wrote the document.
A line break in one can fake a new "SYSTEM:" line, ``<`` and ``>`` can forge the
untrusted-document fence, and a very long one can crowd out everything else.
Every place that puts such a name before a model cleans it here, where it is
used, whatever the place it came from did.
"""

from __future__ import annotations

import re


# Not text_patterns.CONTROL_CHAR_PATTERN: that one keeps tab, newline and
# carriage return, and the newline is what fakes a line.
CONTROL_CHAR_RUNS = re.compile(r"[\x00-\x1f\x7f-\x9f]+")
_FENCE_CHAR_RUNS = re.compile(r"[<>]+")
_WHITESPACE_RUNS = re.compile(r"\s+")

MAX_LABEL_CHARS = 200
"""The longest document title, id or tag a model is shown."""


def one_line(value: object, *, max_chars: int | None = MAX_LABEL_CHARS) -> str:
    """Return ``value`` on one line, without control characters or angle brackets.

    Args:
        value: The name as stored; None gives an empty string.
        max_chars: Cut a longer one here and end it with an ellipsis; None keeps it whole.
    """
    text = "" if value is None else str(value)
    text = CONTROL_CHAR_RUNS.sub(" ", text)
    text = _FENCE_CHAR_RUNS.sub("", text)
    text = _WHITESPACE_RUNS.sub(" ", text).strip()
    if max_chars is not None and len(text) > max_chars:
        text = text[:max_chars].rstrip() + "…"
    return text


__all__ = ["CONTROL_CHAR_RUNS", "MAX_LABEL_CHARS", "one_line"]
