# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The words a template is embedded by.

One builder, so the text the embedding model reads and the check that asks
"did the words change?" cannot disagree.
"""

from __future__ import annotations


def template_embedding_text(name: str, description: str | None) -> str:
    """What the embedding model reads for a template: ``name. description``.

    No description and an empty one read the same, and outer whitespace does
    not count; a change of case does.
    """
    return f"{name.strip()}. {(description or '').strip()}"


__all__ = ["template_embedding_text"]
