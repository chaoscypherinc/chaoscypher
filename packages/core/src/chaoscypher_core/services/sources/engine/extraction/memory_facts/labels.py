# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The labels a memory's facts may use: the packs' own, then the floor's personal ones.

The fact extractor offers every edge template the memory's packs add (their bucket labels:
``likes``, ``has_condition``, ...), then the floor's labels for people, places, work and
things (:data:`FLOOR_FACT_LABELS`). The floor's other labels (``interacts_with``,
``participates_in``, ``associated_with`` ...) are never offered: in run 1 of the memory
extraction test they were where facts were filed when no personal label was meant. A pack
cannot narrow the set yet (no pack field does that; ``internal/TODO.md``).

Examples are the packs' ``examples.relationship_examples`` (``source``, ``type``,
``target``, ``note``), shown as fact lines.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from chaoscypher_core.services.sources.engine.extraction.utils.template_formatter import (
    template_name_to_snake_case,
)


if TYPE_CHECKING:
    from chaoscypher_core.services.sources.engine.extraction.domains.stack import DomainStack


FLOOR_FACT_LABELS: tuple[str, ...] = (
    "parent_of",
    "child_of",
    "sibling_of",
    "spouse_of",
    "friend_of",
    "located_in",
    "employee_of",
    "owner_of",
)
"""The floor's labels a fact may use: people, places, work and things."""

FALLBACK_TARGET_TYPE = "Concept"
"""An object's node type when its label names no target type."""


@dataclass(frozen=True)
class FactLabel:
    """One label a fact may use, as the prompt shows it."""

    name: str
    description: str
    target_types: tuple[str, ...] = ()

    @property
    def target_type(self) -> str:
        """The node type an object of this label gets when it is no person: the first listed."""
        return self.target_types[0] if self.target_types else FALLBACK_TARGET_TYPE


def _label(template: Mapping[str, Any], constraints: Mapping[str, Mapping[str, Any]]) -> FactLabel:
    """A pack edge template as a fact label; the stack's constraints' targets win."""
    name = template_name_to_snake_case(str(template.get("name") or ""))
    targets = constraints.get(name, {}).get("target_types") or template.get("target_types") or []
    return FactLabel(
        name=name,
        description=" ".join(str(template.get("description") or "").split()),
        target_types=tuple(str(t) for t in targets),
    )


def fact_labels(stack: DomainStack) -> tuple[FactLabel, ...]:
    """The packs' edge templates, then the floor's :data:`FLOOR_FACT_LABELS` (a label once)."""
    constraints = stack.edge_type_constraints()
    out: dict[str, FactLabel] = {}
    for pack in stack.packs:
        for template in pack.extra_edge_templates():
            label = _label(template, constraints)
            if label.name:
                out.setdefault(label.name, label)
    floor = {
        template_name_to_snake_case(str(t.get("name") or "")): t
        for t in stack.floor.get_templates()["edge_templates"]
    }
    for name in FLOOR_FACT_LABELS:
        if name in floor:
            out.setdefault(name, _label(floor[name], constraints))
    return tuple(out.values())


def fact_examples(stack: DomainStack) -> tuple[str, ...]:
    """The packs' relationship examples as fact lines, each with its note."""
    out: list[str] = []
    for pack in stack.packs:
        for example in (pack.get_examples() or {}).get("relationship_examples") or []:
            source = str(example.get("source") or "").strip()
            label = str(example.get("type") or "").strip()
            target = str(example.get("target") or "").strip()
            if not (source and label and target):
                continue
            # a concrete sentence number, as an answer writes it (review item 9: a model
            # copied "<n>" from the examples)
            line = f"F|{source}|{label}|{target}|{len(out) + 1}"
            note = " ".join(str(example.get("note") or "").split())
            out.append(f"{line}  ({note})" if note else line)
    return tuple(out)


__all__ = [
    "FALLBACK_TARGET_TYPE",
    "FLOOR_FACT_LABELS",
    "FactLabel",
    "fact_examples",
    "fact_labels",
]
