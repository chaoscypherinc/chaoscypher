# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The memory fact extractor: a chat with packs becomes facts, never free-form entities.

A memory with packs (``mcp.memory.packs``) is extracted here instead of by the document
extractor; a document, and a memory without packs, never come here. The steps:

1. **Lines and speakers** (:mod:`.turns`): code decides who said each line, and numbers the
   sentences within each line.
2. **One extraction call per window** (:mod:`.prompt`): a long chat is read in windows of
   whole turns of at most ``turns.WINDOW_CHARS`` characters, numbered across the chat,
   each prompt headed by the same rules; a window after the first is led by the turn before
   it (read only) and offered the people earlier windows named. It shows numbered sentences
   with their speakers, the
   packs' labels and the floor's personal ones (:mod:`.labels`), the people the graph knows
   and the person's ``instructions``. The answer is only ``F|subject|label|object|n`` lines
   (``n<m`` adds a context sentence), or ``NONE``.
3. **Tolerant parsing** (:mod:`.parse`): one bad fact is dropped by reason; an answer with
   nothing usable in it (or only fact lines of the wrong shape) is retried once
   (:mod:`.ask`). A retry with fact lines is read; one with none fails its window, and the
   link fails only when every window failed. A fact found in two windows is kept once.
4. **One check call** per window with facts (``mcp.memory.check_facts``): keep or drop each
   fact against its sentence, retried once when a verdict is missing; a verdict still
   missing drops its fact.
5. **Records** (:mod:`.records`) in the shape the finalize and the commit read, so
   citations, identity, embeddings and supersession run as they do for every source.

What one link did is counted (:class:`FactCounts`) and kept on the memory's row.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from chaoscypher_core.exceptions import FactAnswerUnusable
from chaoscypher_core.services.sources.engine.deduplication.name_identity import fold
from chaoscypher_core.services.sources.engine.extraction.memory_facts.ask import ask
from chaoscypher_core.services.sources.engine.extraction.memory_facts.labels import (
    fact_examples,
    fact_labels,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.parse import (
    ParsedFacts,
    parse_facts,
    parse_verdicts,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.prompt import (
    check_prompt,
    extract_prompt,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.records import (
    PERSON,
    fact_records,
)
from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import (
    numbered_sentences,
    window_lead,
    windows,
)


if TYPE_CHECKING:
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.labels import (
        FactLabel,
    )
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.parse import Fact
    from chaoscypher_core.services.sources.engine.extraction.memory_facts.turns import Sentence
    from chaoscypher_core.settings import EngineSettings


logger = structlog.get_logger(__name__)

FACT_COUNTS_KEY = "fact_counts"
"""The extraction result's key for what the fact extractor did (:meth:`FactCounts.record`)."""


def fact_pipeline_version() -> str:
    """The first 12 hex of the sha256 of this package's sources: changes whenever the pipeline does."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


@dataclass(frozen=True)
class FactRequest:
    """What one memory's fact extraction reads."""

    text: str
    by: str
    """Who the memory is by: the user's node."""
    packs: tuple[str, ...]
    instructions: tuple[str, ...] = ()
    people: tuple[str, ...] = ()
    """Persons the graph already holds (the seed's), so a later chat names them alike."""
    check: bool = True
    """Check every fact against its sentence (``mcp.memory.check_facts``)."""
    attempt: int = 0
    """Failed links of this memory so far: the retry's seed moves on with it."""


@dataclass
class FactCounts:
    """What one link's fact extraction did: kept on the memory's row."""

    proposed: int = 0
    kept: int = 0
    dropped: Counter[str] = field(default_factory=Counter)
    retries: int = 0
    checked: int = 0
    context_ignored: int = 0
    """Facts kept without the context they cited (``parse.CONTEXT_IGNORED``)."""
    failed_windows: int = 0
    """Windows whose extraction gave no usable answer twice: their facts are lost."""
    failures: list[str] = field(default_factory=list)
    """Why each failed window failed (``extraction: finish_reason length``)."""

    def record(self) -> dict[str, Any]:
        """The counts as plain JSON (``sources.memory_fact_counts``)."""
        return {
            "proposed": self.proposed,
            "kept": self.kept,
            "dropped": dict(sorted(self.dropped.items())),
            "retries": self.retries,
            "checked": self.checked,
            "context_ignored": self.context_ignored,
            "failed_windows": self.failed_windows,
            "failures": list(self.failures),
        }


async def _window_facts(
    request: FactRequest,
    window: Sequence[Sentence],
    sentences: Sequence[Sentence],
    labels: Sequence[FactLabel],
    examples: Sequence[str],
    settings: EngineSettings,
    provider: Any,
    counts: FactCounts,
) -> list[Fact]:
    """One window's facts: one extraction call, then one check call when it found any."""

    def read(answer: str) -> ParsedFacts:
        """Parse one model answer against this window's sentences and labels."""
        return parse_facts(
            answer, sentences, labels, by=request.by, people=request.people, window=window
        )

    prompt = extract_prompt(
        window,
        labels,
        examples=examples,
        people=request.people,
        instructions=request.instructions,
        lead=window_lead(sentences, window),
    )
    answer = await ask(
        provider,
        prompt,
        settings=settings,
        usable=lambda a: read(a).usable,
        step="extraction",
        attempt=request.attempt,
        # the retry's fact lines are read even if they all drop (re-review B2)
        accept_retry=lambda a: read(a).proposed > 0,
    )
    counts.retries += answer.retried
    parsed = read(answer.text)
    counts.proposed += parsed.proposed
    counts.dropped.update(parsed.dropped)
    counts.context_ignored += parsed.context_ignored
    facts = parsed.facts
    if not facts or not request.check:
        return facts
    counts.checked += len(facts)
    verdict = await ask(
        provider,
        check_prompt(facts, sentences, instructions=request.instructions),
        settings=settings,
        usable=lambda a: parse_verdicts(a, len(facts)).usable,
        step="check",
        attempt=request.attempt,
        # a verdict still missing after the retry drops its fact, never the link
        accept_retry=lambda _: True,
    )
    counts.retries += verdict.retried
    verdicts = parse_verdicts(verdict.text, len(facts))
    counts.dropped.update(verdicts.reasons)
    return [f for n, f in enumerate(facts, start=1) if n not in verdicts.dropped]


def _named_people(
    facts: Sequence[Fact], labels: Sequence[FactLabel], by: str, known: Sequence[str]
) -> list[str]:
    """The persons ``facts`` name that ``known`` lacks, by their whole names.

    The subjects besides ``by``, and the objects of labels that point at a person.
    """
    to_person = {label.name for label in labels if PERSON in label.target_types}
    have = {fold(p) for p in known} | {fold(by)}
    out: list[str] = []
    for fact in facts:
        for name in (fact.subject, fact.object if fact.label in to_person else None):
            if name and fold(name) not in have:
                have.add(fold(name))
                out.append(name)
    return out


async def extract_facts(
    request: FactRequest,
    *,
    settings: EngineSettings,
    stack: Any,
    provider: Any,
    small_chunks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The facts of one memory as extraction records, with :data:`FACT_COUNTS_KEY`.

    Args:
        request: The memory.
        settings: The engine's settings.
        stack: The memory's packs on the floor (``DomainStack``).
        provider: The extraction model (``chat``).
        small_chunks: The memory's stored chunks (``id``, ``content``).

    Raises:
        FactAnswerUnusable: Every window's extraction gave no usable answer twice. A window
            that fails alone loses only its own facts (``failed_windows``, ``failures``);
            the check never fails a link (a missing verdict drops its fact).
    """
    labels = fact_labels(stack)
    sentences = numbered_sentences(request.text)
    counts = FactCounts()
    facts: list[Fact] = []
    seen: set[tuple[str, str, str]] = set()
    examples = fact_examples(stack)
    # a long chat is read in windows of whole turns, numbered globally (review item 7)
    parts = windows(sentences)
    last_error: FactAnswerUnusable | None = None
    people = list(request.people)
    for window in parts:
        try:
            found = await _window_facts(
                replace(request, people=tuple(people)),
                window,
                sentences,
                labels,
                examples,
                settings,
                provider,
                counts,
            )
        except FactAnswerUnusable as error:
            # one window's failure fails that window only, counted (re-review B2)
            counts.retries += 1  # the failing call took its retry
            counts.failed_windows += 1
            counts.failures.append(f"{error.step}: {error.reason}")
            last_error = error
            continue
        # the people a window named are offered to the windows after it (re-review minor)
        people.extend(_named_people(found, labels, request.by, people))
        for fact in found:
            key = (fold(fact.subject), fact.label, fold(fact.object))
            if key in seen:
                counts.dropped["duplicate"] += 1
                continue
            seen.add(key)
            facts.append(fact)
    counts.kept = len(facts)
    if last_error is not None and counts.failed_windows == len(parts):
        # every window failed: the link fails, its row keeps what it did and why
        last_error.counts = counts.record()
        raise last_error
    entities, relationships = fact_records(
        facts,
        sentences,
        labels,
        people=request.people,
        text=request.text,
        small_chunks=small_chunks,
    )
    logger.info("memory_facts_extracted", **counts.record())
    return {
        "entities": entities,
        "relationships": relationships,
        "cached_embeddings": [],
        "chunk_ids": [[str(c["id"]) for c in small_chunks if c.get("id")]],
        FACT_COUNTS_KEY: counts.record(),
    }


__all__ = [
    "FACT_COUNTS_KEY",
    "FactCounts",
    "FactRequest",
    "extract_facts",
    "fact_pipeline_version",
]
