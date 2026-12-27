# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What a person changed on a node or an edge a source made (``person_edits``, migration 0032).

A row's text is the fold of its member sources' readings, computed again whenever a source
comes or goes. A person's correction is no source's reading, and it must win over all of
them, so it is kept beside the row and laid over whatever the sources say. Only the fields
the person changed are kept: every other field goes on following the sources.

The shape is ``{"label": str, "properties": {key: value}, "removed": [key]}``, each part
present only when it holds something; None when the person changed nothing.

The graph repository is the one place these are applied: a write that is not a person's
(``update_node``, ``update_edge``, a merge, a package's upsert) has the row's edits laid
over it there, so no caller can forget them. They hold no row alive: a row no source
attests any more is deleted with its edits. Only when its source is to be read again
(a re-commit, a re-extraction, a changed page) are they held for that source's next commit
(``hold_person_edits``, ``restore_person_edits``).

A node or edge a person typed in, with no source, is their edit whole (``by_person``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from chaoscypher_core.services.graph.resolution.apply import RESOLVED_FROM
from chaoscypher_core.services.sources.engine.deduplication.embedding_generator import (
    NODE_PROVENANCE_KEYS,
)
from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
    ATTESTED_NAMES_KEY,
    GIVEN_ALIASES_KEY,
    MERGED_NAMES_KEY,
)


type Edits = dict[str, Any]
"""The stored shape; see the module docstring."""
type Content = tuple[str, dict[str, Any]]
"""A row's label and properties."""

BOOKKEEPING_KEYS = frozenset(
    {ATTESTED_NAMES_KEY, GIVEN_ALIASES_KEY, MERGED_NAMES_KEY, RESOLVED_FROM, *NODE_PROVENANCE_KEYS}
)
"""Properties the program writes about where a row's text came from. Never a person's edit: a
client that sends the properties without them (a full replacement) means nothing by it, and
they must go on naming the sources the row has now."""

_ABSENT = object()


def lay_over(edits: Edits | None, label: str, properties: Mapping[str, Any]) -> Content:
    """``label`` and ``properties`` with the person's edits over them."""
    props = dict(properties)
    if not edits:
        return label, props
    for key in edits.get("removed") or ():
        props.pop(key, None)
    props.update(edits.get("properties") or {})
    return str(edits.get("label") or label), props


def record(edits: Edits | None, before: Content, after: Content, sources: Content | None) -> Edits:
    """The row's edits once a person has changed it from ``before`` to ``after``.

    A field is the person's when they changed it now or earlier. ``sources`` is what the
    row's sources say (None when that is not known): an edited field they now set back to it
    follows the sources again; one they leave alone stays theirs, whatever the sources say.
    A field changed for the first time is always recorded, equal or not: the row did not
    read as the sources do (the resolver took an alias off it), so it is a choice.
    """
    had_label = "label" in (edits or {})
    label_changed = after[0] != before[0]
    label: Any = after[0] if had_label or label_changed else _ABSENT
    if had_label and label_changed and sources is not None and after[0] == sources[0]:
        label = _ABSENT
    old = edited_properties(edits)
    changed = {
        k
        for k in (before[1].keys() | after[1].keys()) - BOOKKEEPING_KEYS
        if before[1].get(k, _ABSENT) != after[1].get(k, _ABSENT)
    }
    following = {
        k
        for k in old & changed
        if sources is not None and after[1].get(k, _ABSENT) == sources[1].get(k, _ABSENT)
    }
    mine = (old | changed) - following
    return _edits(
        label,
        {k: after[1][k] for k in mine if k in after[1]},
        {k for k in mine if k not in after[1]},
    )


def join(kept: Edits | None, dropped: Edits | None) -> Edits:
    """The edits of a row another folds into: both rows' edits, the kept row's where both have one."""
    kept, dropped = kept or {}, dropped or {}
    own = edited_properties(kept)
    return _edits(
        kept.get("label", dropped.get("label", _ABSENT)),
        {
            **{k: v for k, v in (dropped.get("properties") or {}).items() if k not in own},
            **(kept.get("properties") or {}),
        },
        {*(kept.get("removed") or ()), *(set(dropped.get("removed") or ()) - own)},
    )


def edited_properties(edits: Edits | None) -> set[str]:
    """The property keys a person set or removed."""
    edits = edits or {}
    return {*(edits.get("properties") or {}), *(edits.get("removed") or ())}


def edited_fields(edits: Edits | None) -> list[str]:
    """The names of the fields a person set or removed: ``"label"`` first, then the properties, sorted."""
    return [*(["label"] if "label" in (edits or {}) else []), *sorted(edited_properties(edits))]


def refused(edits: Edits | None, asked: tuple[str | None, Mapping[str, Any] | None]) -> list[str]:
    """The fields of ``asked`` (a label, the properties to set) that a person's edits override.

    What an agent asked for and did not get: ``"label"`` first, then the property keys, sorted.
    As in the agents' tool, a property not named is not asked for, and None asks to remove it.
    """
    label, asked_props = asked
    out = ["label"] if label is not None and lay_over(edits, label, {})[0] != label else []
    wanted = {k: _ABSENT if v is None else v for k, v in (asked_props or {}).items()}
    _, kept = lay_over(edits, "", {})
    out += sorted(
        k for k in edited_properties(edits) & wanted.keys() if kept.get(k, _ABSENT) != wanted[k]
    )
    return out


def _edits(label: Any, properties: dict[str, Any], removed: set[str]) -> Edits:
    """The stored shape, with only the parts that hold something; empty when none does."""
    out: Edits = {}
    if label is not _ABSENT:
        out["label"] = label
    if properties:
        out["properties"] = properties
    if removed:
        out["removed"] = sorted(removed)
    return out


__all__ = [
    "BOOKKEEPING_KEYS",
    "Content",
    "Edits",
    "edited_fields",
    "edited_properties",
    "join",
    "lay_over",
    "record",
    "refused",
]
