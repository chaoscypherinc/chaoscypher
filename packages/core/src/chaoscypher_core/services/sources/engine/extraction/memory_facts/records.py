# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A chat's facts as the extraction records the finalize and the commit already read.

Each fact is an edge with its pack label from a Person (the memory's ``by`` for the user, or
the person named) to its object: a Person when the object names a person of the chat or of
the graph, else the label's first target type. Nodes carry no description and no
properties, so a node's definition never holds a fact. Each edge is cited on its one
sentence; a context sentence, when the fact has one, follows it in the edge's evidence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
    NAMED_AS_WRITTEN_KEY,
    fact_type_rank,
    fold,
)
from chaoscypher_core.services.sources.engine.extraction.orchestration import (
    stamp_group_evidence,
)
from chaoscypher_core.services.sources.engine.extraction.utils.sentence_splitter import (
    resolve_evidence,
)


if TYPE_CHECKING:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.labels import (
        FactLabel,
    )
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.parse import Fact
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import Sentence


PERSON = "Person"
CONTEXT_ROLE = "context"
"""The evidence role of a fact's context sentence (the question before a short reply): stored
after the user's own sentence, never its backing."""
FACT_CONFIDENCE = 1.0
"""Every fact's confidence: the model reports none, and the check already passed it."""


def _sent_ref(numbers: Sequence[int]) -> str:
    """Sentence numbers as sorted, unique ``S<n>`` refs joined by commas."""
    return ", ".join(f"S{n}" for n in sorted(set(numbers)))


def fact_records(
    facts: Sequence[Fact],
    sentences: Sequence[Sentence],
    labels: Sequence[FactLabel],
    *,
    people: Sequence[str],
    text: str,
    small_chunks: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(entities, relationships)`` for ``facts``, stamped with their evidence and chunks.

    Args:
        facts: The kept facts (their ends already named: the user is the ``by`` name).
        sentences: The chat's numbered sentences.
        labels: The labels the facts use (the object's type).
        people: Names the graph already holds as persons (the seed's).
        text: The memory's text.
        small_chunks: The memory's stored chunks (``id``, ``content``).
    """
    by_label = {label.name: label for label in labels}
    persons = {fold(f.subject) for f in facts} | {fold(p) for p in people}
    entities: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    cited: dict[int, list[int]] = {}

    def node(name: str, entity_type: str, sentence: int) -> int:
        key = fold(name)
        if key in index:
            # one name, one node: the more specific type wins (review item 13)
            held = entities[index[key]]
            if fact_type_rank(entity_type) > fact_type_rank(held["type"]):
                held["type"] = entity_type
        else:
            index[key] = len(entities)
            entities.append(
                {
                    "name": name,
                    "type": entity_type,
                    "aliases": [],
                    "confidence": FACT_CONFIDENCE,
                    "description": "",
                    # named by the person's own phrase: one node with another only under
                    # the same whole name (the deduplication's and the resolver's rule)
                    "properties": {NAMED_AS_WRITTEN_KEY: True},
                    "chunk_index": 0,
                }
            )
        cited.setdefault(index[key], []).append(sentence)
        return index[key]

    relationships: list[dict[str, Any]] = []
    for fact in facts:
        source = node(fact.subject, PERSON, fact.sentence)
        target_type = PERSON if fold(fact.object) in persons else by_label[fact.label].target_type
        target = node(fact.object, target_type, fact.sentence)
        relationships.append(
            {
                "source": source,
                "target": target,
                "type": fact.label,
                "confidence": FACT_CONFIDENCE,
                "justification": "",
                "properties": {},
                "sent_ref": f"S{fact.sentence}",
                "chunk_index": 0,
            }
        )
    for i, entity in enumerate(entities):
        entity["sent_ref"] = _sent_ref(cited[i])
    texts = [s.text for s in sentences]
    chunks = [c for c in small_chunks if c.get("id")]
    ids = [str(c["id"]) for c in chunks]
    stamp_group_evidence(
        [*entities, *relationships],
        sentences=texts,
        small_chunk_ids=ids,
        chunks_by_id={str(c["id"]): c for c in chunks} or None,
        fallback_chunk_id=ids[0] if ids else None,
        group_text=text,
    )
    for fact, rel in zip(facts, relationships, strict=True):
        if fact.context is not None:
            # after the user's own sentence, marked: context is never the fact's backing
            context = resolve_evidence(f"S{fact.context}", texts, chunks)
            rel["evidence"] = [
                *rel["evidence"],
                *({**e, "role": CONTEXT_ROLE} for e in context),
            ]
    return entities, relationships


__all__ = ["CONTEXT_ROLE", "FACT_CONFIDENCE", "PERSON", "fact_records"]
