# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""YAML that came with an uploaded file, loaded without letting its aliases explode.

An alias (``*name``) costs a few characters and stands for everything its anchor holds,
so nested ones multiply: under 400 bytes become a document of a million entries. Loading
one is cheap, since the parts are shared; writing it out or walking it is not.
"""

from __future__ import annotations

from typing import Any

import yaml

from chaoscypher_core.exceptions import ValidationError


# How far a document may grow: this much for any (a small file of ordinary anchors),
# and this many times its own length. Reuse in a hand-written file stays far below.
_ALWAYS_ALLOWED = 100_000
_GROWTH = 10


def _expanded_size(node: yaml.Node, sizes: dict[int, int | None]) -> int:
    """The size of ``node`` with every alias written out: one per node, plus its text."""
    key = id(node)
    if key in sizes:
        size = sizes[key]
        if size is None:
            msg = "The YAML holds a value that contains itself"
            raise ValidationError(msg, field="content")
        return size
    sizes[key] = None
    if isinstance(node, yaml.MappingNode):
        size = 1 + sum(_expanded_size(part, sizes) for pair in node.value for part in pair)
    elif isinstance(node, yaml.SequenceNode):
        size = 1 + sum(_expanded_size(part, sizes) for part in node.value)
    else:
        size = 1 + len(node.value)
    sizes[key] = size
    return size


def load_untrusted_yaml(text: str) -> Any:
    """Load one YAML document of plain values (``yaml.safe_load``), refusing an alias bomb.

    Raises:
        ValidationError: Written out, the aliases make far more than the text itself, or a
            value contains itself.
        yaml.YAMLError: The text is not YAML.
    """
    loader = yaml.SafeLoader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        if _expanded_size(node, {}) > _ALWAYS_ALLOWED + _GROWTH * len(text):
            msg = "The YAML repeats itself through aliases into far more than was written"
            raise ValidationError(msg, field="content")
        return loader.construct_document(node)
    finally:
        loader.dispose()
