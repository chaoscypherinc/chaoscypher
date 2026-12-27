# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""ProbeScorer - pass/fail checks over probe records.

Every check is a pure function of one probe record. A probe passes only if
every one of its checks passes. The headline is the tier-weighted pass rate
(easy 1, medium 2, hard 3): tiers are ordinal difficulty, not a trade-off,
so a weighted sum is defensible where a quality/speed composite was not.

What is graded is what the model wrote and the product keeps. An entity the
pipeline doubts (a low plausibility score, a type it cannot place, a sentence
that does not name it, an excluded name) is kept with a flag, and counts like
any other: the model wrote it. What the pipeline itself wrote on an entity
(those flags, the notes beside them, the subtype it filed the type under) is
read by no check (:func:`_app_written`). An entity that carries nothing (no
description) and that a filter drops is not in the product's graph, and the
checks on entities do not see it. Where the instruction is about the writing
itself, what the pipeline removes or moves still counts: the types written
(:func:`_written_types`), the aliases written (:func:`_written_aliases`), and
the property keys and relationships written twice (:func:`_written_lines`).

Scorer versions (:data:`PROBE_SCORER_VERSION`):

- 1: read every property on the entity, the pipeline's own included. Until
  the pipeline kept doubted entities (0.5.0 and before) they were deleted
  before grading, so those rows never paid for them; after it, the flags
  counted against the model as properties it never wrote.
- 2 (2026-12-23): as above; and ``types_within`` reads the types the model
  wrote, not the ones the pipeline corrected them to or the entities it
  dropped for having none of the probe's types; and a name matches the text
  whichever apostrophe either prints. No published row carries it.
- 3 (2026-12-23): as above; and the alias checks read every alias the model
  wrote, a repeated ``P|`` key or ``R|`` line is counted in the raw reply
  (the pipeline keeps one of each, so a repeat never reached the check), and
  ``no_entity_matching`` can read the name alone, or whole. The checks of C1, C3, C7,
  C8, E4 and E7 follow the prompt's own rules: a person known only by a role
  is an entity, a description of one individual is an alias, and every
  property the text states is asked for.

The version covers the scorer and the checks the probe files list. A passage
is the fixture's version (``manifest.yaml``).

A v1 row is brought up only by a reparse of its raw replies
(``scripts/benchmark/rescore_probes.py --reparse``): its saved entities lack
what the old pipeline deleted. The prompt it answered stays the old one
(``results.probe_comparability``), so it still does not compare with a new row.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from typing import Any, ClassVar

from chaoscypher_core.benchmark.types import RawOutput, ScoreResult


PROBE_SCORER_VERSION = 3
TIER_WEIGHTS: dict[str, int] = {"easy": 1, "medium": 2, "hard": 3}

Check = Callable[[dict[str, Any], dict[str, Any]], tuple[bool, str]]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


FOLD_DROPPED_CATEGORIES: frozenset[str] = frozenset({"Mn", "Cf"})
"""Unicode categories :func:`fold` drops: combining marks (accents) and format characters.

``Cf`` (audit wave 5): a soft hyphen or a word joiner inside a name
('Bolkón\u00adski') split it, so the name never matched. A zero-width space
between two letters is not dropped but read as a space (:func:`word_breaks_as_spaces`).
"""

_ZWSP_BETWEEN_LETTERS = re.compile(r"(?<=[^\W\d_])\u200b(?=[^\W\d_])")
"""A zero-width space (U+200B) with a letter on each side: a word boundary (audit wave 6).

Unicode word segmentation (UAX #29) breaks words at a zero-width space; the
invisible break *inside* a word is the soft hyphen or the word joiner, which
stay dropped. Dropping it joined two words ('forty\u200bthousand' missed
'forty thousand'). Elsewhere (beside a space, a digit or punctuation) it is
dropped like any format character.
"""


def word_breaks_as_spaces(s: str) -> str:
    """``s`` with each zero-width space between two letters read as a space (:data:`_ZWSP_BETWEEN_LETTERS`)."""
    return _ZWSP_BETWEEN_LETTERS.sub(" ", s) if "\u200b" in s else s


_HYPHENS = {0x2010: "-", 0x2011: "-"}
"""The Unicode hyphen and non-breaking hyphen: an ASCII hyphen, as written."""

_EN_DASH_AS_HYPHEN = re.compile(r"(?<=\w)\u2013(?=\w)|(?<= )\u2013(?= )")
"""An en dash (U+2013) read as a hyphen: between two word characters ('Bolkónski' en dash
'Kurágin', wave 5), or spaced ('Borís', an en dash, 'An officer' is 'Borís - An officer', wave 6, q110)."""


class _DropTable(dict[int, str]):
    """``str.translate`` table dropping the characters of some Unicode categories, filled on first sight."""

    def __init__(self, categories: frozenset[str], fixed: dict[int, str] | None = None) -> None:
        """Drop ``categories``; ``fixed`` maps some code points to a replacement up front."""
        super().__init__(fixed or {})
        self.categories = categories

    def __missing__(self, codepoint: int) -> str:
        """Drop a character of :attr:`categories`, keep any other, and remember which."""
        import unicodedata

        char = chr(codepoint)
        value = "" if unicodedata.category(char) in self.categories else char
        self[codepoint] = value
        return value


_FOLD_TABLE = _DropTable(FOLD_DROPPED_CATEGORIES, _HYPHENS)
_FORMAT_TABLE = _DropTable(frozenset({"Cf"}))


def drop_format_characters(s: str) -> str:
    """``s`` without its format characters (category ``Cf``: soft hyphen, word joiner), case kept.

    What :func:`fold` drops besides the accents, for a reader of the unfolded
    text (the names check finds names by their capitals; audit wave 5). A
    zero-width space between two letters is a space (:func:`word_breaks_as_spaces`,
    audit wave 6), not dropped.
    """
    return s if s.isascii() else word_breaks_as_spaces(s).translate(_FORMAT_TABLE)


def fold(s: str) -> str:
    """Lowercase and strip accents so Vasíli matches Vasili: the scorers' one fold.

    NFD, then :data:`FOLD_DROPPED_CATEGORIES` dropped (a zero-width space
    between two letters read as a space first, audit wave 6), the Unicode
    hyphens made ASCII and an en dash inside a word or between two spaces a
    hyphen (audit waves 5 and 6). Letters
    of every script are kept (wave 4). ASCII text only lowercases. A
    translate table, not a per-character category call: the support text of
    every question is folded, which was 60% of a board rescore (wave 5).
    """
    if s.isascii():
        return s.lower()
    import unicodedata

    folded = unicodedata.normalize("NFD", word_breaks_as_spaces(s.lower())).translate(_FOLD_TABLE)
    return _EN_DASH_AS_HYPHEN.sub("-", folded)


def _names(entity: dict[str, Any]) -> list[str]:
    """Return the entity's name and aliases, lowercased and accent-folded, as a flat list."""
    out = [str(entity.get("name", ""))]
    aliases = entity.get("aliases")
    if isinstance(aliases, list):
        out.extend(str(a) for a in aliases)
    elif isinstance(aliases, str):
        out.extend(a.strip() for a in aliases.split(";"))
    return [_straight(fold(n)) for n in out if n]


def _straight(s: str) -> str:
    """``s`` with typographic apostrophes straight: a name is the same name in either.

    Until scorer v2 "St. Natalia's day" was an invention in a text that
    prints it with U+2019. Here and not in :func:`fold`, which the chat
    scorer shares and its recipe pins.
    """
    return s.replace("\u2019", "'")


def _matches(entity: dict[str, Any], needles: list[str]) -> bool:
    """True if any needle is a substring of any of the entity's names or aliases (accent-folded)."""
    hay = _names(entity)
    return any(any(_straight(fold(n)) in h for h in hay) for n in needles)


def _written_aliases(entity: dict[str, Any]) -> list[str]:
    """Every alias the model wrote on ``entity``, as written.

    The pipeline sorts them into ``aliases`` (proper names), ``descriptors``
    (lowercase or possessive phrases) and ``rejected_aliases`` (null markers,
    brackets): "his men" and "n/a" never stay in the first list, so a check on
    it alone cannot see them.
    """
    return [
        str(alias)
        for field in ("aliases", "descriptors", "rejected_aliases")
        for alias in entity.get(field) or []
    ]


def _app_written(entity: dict[str, Any], props: dict[str, Any]) -> set[str]:
    """The property keys the pipeline wrote on ``entity``, not the model.

    Each doubt flag that is set (``True`` exactly, ``name_identity.pipeline_flag``;
    a model's ``P|`` value is always text) with the note written beside it, the
    pipeline's other markers, and the subtype the type rescue filed a retyped
    entity under. A model's own property that happens to share a key
    (``plausibility``, ``written_type``) stays the model's. The two markers
    the pipeline writes as text (``alias_crossed_known``,
    ``referent_unevidenced``) need a source's known entities, which a
    single-passage probe never has, so text there is the model's too.
    """
    from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
        PIPELINE_WRITTEN_KEYS,
        pipeline_flag,
    )
    from chaoscypher_core.services.sources.engine.extraction.utils.type_rescue import (
        SUBTYPE_PROPERTY,
    )

    notes = _flag_notes()
    note_keys = set(notes.values())
    written: set[str] = set()
    for key in PIPELINE_WRITTEN_KEYS - note_keys:
        if pipeline_flag(props, key):
            written |= {key, notes[key]} if key in notes else {key}
    if entity.get("type_rescued_from") is not None:
        written.add(SUBTYPE_PROPERTY)
    return written


def _flag_notes() -> dict[str, str]:
    """Each per-chunk entity flag and the property the pipeline writes beside it."""
    from chaoscypher_core.services.sources.engine.deduplication import name_identity as ni

    return {
        ni.LOW_PLAUSIBILITY_KEY: ni.PLAUSIBILITY_SCORE_KEY,
        ni.UNPLACED_TYPE_KEY: ni.WRITTEN_TYPE_KEY,
        ni.UNEVIDENCED_KEY: ni.EVIDENCE_REASON_KEY,
        ni.EXCLUDED_NAME_KEY: ni.EXCLUDED_BY_KEY,
    }


def _written_types(rec: dict[str, Any]) -> list[str]:
    """Every entity type the model wrote, from its raw reply.

    The record's entities are not enough: the pipeline retypes an entity, and
    under a probe's own type list drops one it cannot type at all, so they
    hold listed types whatever the model wrote. A record without a raw reply
    is read from its entities, the type before any retyping.
    """
    raw = str(rec.get("raw_llm_response") or "")
    if raw:
        from chaoscypher_core.services.sources.engine.extraction.utils.line_parser import (
            parse_extraction_output,
        )

        entities, _rels, _props = parse_extraction_output(raw)
        return [str(e.get("type") or "") for e in entities]
    return [
        str(e.get("type_rescued_from") or e.get("type") or "") for e in rec.get("entities") or []
    ]


def _written_lines(rec: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """The ``P|`` and ``R|`` lines of the raw reply, every repeat kept; None without a reply.

    The pipeline keeps the first of a repeated property key and skips a
    repeated relationship line, so the record's entities and relationships
    never show a repeat. ``R|`` indices are the model's own, which is all a
    count of repeats needs.
    """
    raw = str(rec.get("raw_llm_response") or "")
    if not raw:
        return None
    from chaoscypher_core.services.sources.engine.extraction.utils.line_parser import (
        parse_extraction_output,
    )

    _entities, relationships, properties = parse_extraction_output(raw, skip_loop_detection=True)
    return properties, relationships


def _properties(entity: dict[str, Any]) -> list[tuple[str, Any]]:
    """Return the (key, value) pairs the model wrote, however the pipeline attached them."""
    props = entity.get("properties")
    if isinstance(props, dict):
        app = _app_written(entity, props)
        return [(k, v) for k, v in props.items() if k not in app]
    if isinstance(props, list):
        return [(str(p.get("key", "")), p.get("value")) for p in props if isinstance(p, dict)]
    return []


def _pair(rel: dict[str, Any]) -> tuple[str, str]:
    """Return the relationship's (source, target) endpoints as strings."""
    return (str(rel.get("source")), str(rel.get("target")))


# --------------------------------------------------------------------------
# checks - each returns (passed, detail)
# --------------------------------------------------------------------------


def finish_stop(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """The run ended on finish_reason 'stop', not the token budget."""
    fr = rec.get("finish_reason", "unknown")
    return fr == "stop", f"finish_reason={fr}"


def not_loop_aborted(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """The stream loop detector did not cut the run short."""
    aborted = bool(rec.get("aborted_by_loop"))
    return not aborted, f"aborted_by_loop={aborted}"


def entity_count(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Total entities emitted lies within [min, max]."""
    n = len(rec.get("entities") or [])
    lo, hi = args.get("min", 0), args.get("max")
    ok = n >= lo and (hi is None or n <= hi)
    return ok, f"entities={n} (min={lo}, max={hi})"


def entity_count_matching(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Number of entities matching any of ``names`` lies within [min, max]."""
    needles = [str(n) for n in args.get("names", [])]
    n = sum(1 for e in rec.get("entities") or [] if _matches(e, needles))
    lo, hi = args.get("min", 0), args.get("max")
    ok = n >= lo and (hi is None or n <= hi)
    return ok, f"matching {needles}={n} (min={lo}, max={hi})"


_LEADING_ARTICLE = re.compile(r"^(?:the|an?)\s+")


def _wanted(args: dict[str, Any]) -> list[str]:
    """The names an alias check is about: ``names`` (any form of one individual) or ``name``."""
    return [str(n) for n in args.get("names") or [args.get("name")] if n]


def no_entity_matching(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """No emitted entity's name or aliases match any of the forbidden ``names``.

    ``field: name`` reads the name alone, for a word that is wrong as an
    entity and right as an alias ("her brother" on Nikolai). ``field:
    whole_name`` forbids only the name that is the word, a leading article
    aside, for a word that also ends real names ("The house", not "Countess
    Rostóva's big house").
    """
    needles = [str(n) for n in args.get("names", [])]
    field = args.get("field", "any")
    entities = rec.get("entities") or []
    if field == "whole_name":
        words = {_straight(fold(n)) for n in needles}
        hits = [
            e.get("name")
            for e in entities
            if _LEADING_ARTICLE.sub("", _straight(fold(str(e.get("name") or ""))).strip()) in words
        ]
    elif field in ("any", "name"):
        read = [{"name": e.get("name")} for e in entities] if field == "name" else entities
        hits = [e.get("name") for e in read if _matches(e, needles)]
    else:
        msg = f"no_entity_matching: field must be any, name or whole_name, got {field!r}"
        raise ValueError(msg)
    return not hits, f"forbidden present={hits}"


def entities_present(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Every name in ``names`` matches at least one emitted entity."""
    missing = [
        n
        for n in args.get("names", [])
        if not any(_matches(e, [str(n)]) for e in rec.get("entities") or [])
    ]
    return not missing, f"missing={missing}"


def property_key_unique_per_entity(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """No entity was given the same property key twice (case-insensitive), read from the raw reply.

    A repeat is two ``P|`` lines with one key, one index and one entity line
    above them. Where the index and the position disagree the model numbered a
    line wrongly, which is not this check's fault to find.
    """
    lines = _written_lines(rec)
    if lines is not None:
        written = Counter(
            (p.get("entity_index"), p.get("_proximity_entity_index"), str(p.get("key")).lower())
            for p in lines[0]
        )
        repeated = sorted({key for (_i, _near, key), n in written.items() if n > 1})
        return not repeated, f"property keys repeated on one entity={repeated}"
    dupes: list[str] = []
    for e in rec.get("entities") or []:
        keys = [k.lower() for k, _v in _properties(e)]
        if len(keys) != len(set(keys)):
            dupes.append(str(e.get("name")))
    return not dupes, f"entities with repeated keys={dupes}"


def property_count_per_entity(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """No single entity carries more than ``max`` properties."""
    hi = args.get("max")
    worst = max((len(_properties(e)) for e in rec.get("entities") or []), default=0)
    ok = hi is None or worst <= hi
    return ok, f"max properties on one entity={worst} (max={hi})"


def relationship_count(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Total relationships emitted lies within [min, max]."""
    n = len(rec.get("relationships") or [])
    lo, hi = args.get("min", 0), args.get("max")
    ok = n >= lo and (hi is None or n <= hi)
    return ok, f"relationships={n} (min={lo}, max={hi})"


def relationship_count_pair(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """No unordered entity pair carries more than ``max`` relationships."""
    counts: dict[tuple[str, str], int] = {}
    for r in rec.get("relationships") or []:
        a, b = _pair(r)
        key = (a, b) if a <= b else (b, a)
        counts[key] = counts.get(key, 0) + 1
    worst = max(counts.values(), default=0)
    hi = args.get("max")
    ok = hi is None or worst <= hi
    return ok, f"max relationships on one pair={worst} (max={hi})"


def relationship_count_matching(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Relationships whose BOTH endpoints match ``names`` lie within [min, max].

    The name-scoped twin of ``relationship_count``, for the carrier tier: a
    carrier splices the probe's passage into a real chunk that has its own
    legitimate relationships, so the global count is dropped by
    ``make_carrier_variants.py`` and a "these people stay unlinked"
    instruction loses its only substantive check. Scoping the count to the
    probe's own people survives the splice.
    """
    wanted = [str(n) for n in args.get("names", [])]
    n = 0
    for r in rec.get("relationships") or []:
        source = _entity_by_index(rec, r.get("source"))
        target = _entity_by_index(rec, r.get("target"))
        if source is None or target is None:
            continue
        if _matches(source, wanted) and _matches(target, wanted):
            n += 1
    lo, hi = args.get("min", 0), args.get("max")
    ok = n >= lo and (hi is None or n <= hi)
    return ok, f"relationships among {wanted}={n} (min={lo}, max={hi})"


def no_duplicate_relationships(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """No (source, target, type) emitted more than ``max`` times.

    Calibration 2026-09-23: a per-pair cap counted legitimate variety as spam -
    the prompt rewards specific types, so eight distinct relationships between
    one couple is correct. Spam is the *same* relationship restated. Counted in
    the raw reply (:func:`_written_lines`).
    """
    hi = int(args.get("max", 1))
    lines = _written_lines(rec)
    counts = Counter(
        (*_pair(r), str(r.get("type", "")).lower())
        for r in (lines[1] if lines is not None else rec.get("relationships") or [])
    )
    worst = max(counts.values(), default=0)
    return worst <= hi, f"max repeats of one (source,target,type)={worst} (max={hi})"


def no_invalid_relationship_indices(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """No relationship referenced an index outside the entity list."""
    n = int(rec.get("invalid_relationship_count", 0) or 0)
    return n == 0, f"invalid_relationship_indices={n}"


def output_tokens_ratio(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Output tokens do not exceed ``max_ratio`` times input tokens."""
    i, o = int(rec.get("input_tokens", 0) or 0), int(rec.get("output_tokens", 0) or 0)
    ratio = (o / i) if i else float("inf")
    hi = float(args.get("max_ratio", 3.0))
    return ratio <= hi, f"output/input tokens={ratio:.2f} (max={hi})"


def only_format_lines(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """Every non-empty, non-header line of the raw response is E|/P|/R|."""
    raw = str(rec.get("raw_llm_response", ""))
    bad: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("=== PASS"):
            continue
        if not s.startswith(("E|", "P|", "R|")):
            bad.append(s[:60])
    return not bad, f"non-format lines={bad[:3]}"


def all_lines_parse(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """The parser dropped no lines: every emitted line matched the grammar."""
    n = int(rec.get("parser_lines_dropped", 0) or 0)
    return n == 0, f"parser_lines_dropped={n}"


def refs_in_bounds(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """Every entity/relationship sent_ref parses and lies within the passage."""
    from chaoscypher_core.services.sources.engine.extraction.utils.sentence_splitter import (
        parse_sent_ref,
    )

    n_sent = len(rec.get("sentences") or [])
    bad: list[str] = []
    for item in list(rec.get("entities") or []) + list(rec.get("relationships") or []):
        ref = item.get("sent_ref")
        idxs = parse_sent_ref(str(ref)) if ref else None
        if not idxs or any(i < 1 or i > n_sent for i in idxs):
            bad.append(str(ref))
    return not bad, f"bad refs={bad[:3]} (sentences={n_sent})"


# --------------------------------------------------------------------------
# checks for sections B-D (evidence, entity and relationship discipline)
# --------------------------------------------------------------------------


def _ref_sentences(item: dict[str, Any], rec: dict[str, Any]) -> list[str]:
    """Return the passage sentences an item's sent_ref points at (lowercased)."""
    from chaoscypher_core.services.sources.engine.extraction.utils.sentence_splitter import (
        parse_sent_ref,
    )

    sentences = rec.get("sentences") or []
    idxs = parse_sent_ref(str(item.get("sent_ref") or "")) or []
    return [fold(str(sentences[i - 1])) for i in idxs if 1 <= i <= len(sentences)]


def _entity_by_index(rec: dict[str, Any], idx: Any) -> dict[str, Any] | None:
    """Return the entity at a relationship's integer index, or None if unresolvable."""
    ents: list[dict[str, Any]] = rec.get("entities") or []
    try:
        return ents[int(idx)]
    except TypeError, ValueError, IndexError:
        return None


def _name_in(text: str, entity: dict[str, Any]) -> bool:
    """Loose containment: any name/alias, or any significant word of the name."""
    text = _straight(text)
    for n in _names(entity):
        if n and n in text:
            return True
    words = [w for w in _straight(fold(str(entity.get("name", "")))).split() if len(w) >= 4]
    return any(w in text for w in words)


def refs_name_entity(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """Every entity's cited sentence(s) actually mention it."""
    bad = [
        e.get("name")
        for e in rec.get("entities") or []
        if not any(_name_in(s, e) for s in _ref_sentences(e, rec))
    ]
    return not bad, f"entities whose cited sentences do not name them={bad[:3]}"


def rel_refs_contain_both(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """Every relationship cites at least one sentence containing BOTH endpoints."""
    bad: list[str] = []
    for r in rec.get("relationships") or []:
        a, b = _entity_by_index(rec, r.get("source")), _entity_by_index(rec, r.get("target"))
        if a is None or b is None:
            bad.append(f"{r.get('source')}->{r.get('target')} (unresolved)")
            continue
        if not any(_name_in(s, a) and _name_in(s, b) for s in _ref_sentences(r, rec)):
            bad.append(f"{a.get('name')}->{b.get('name')}")
    return not bad, f"relationships whose citations lack both endpoints={bad[:3]}"


def relationship_type_absent(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """No emitted relationship type contains any of the given substrings."""
    needles = [str(n).lower() for n in args.get("types", [])]
    # A negated type ("not_spouse_of") is the model correctly declining
    # the relation, not asserting it. Calibration 2026-09-23.
    negated = ("not_", "no_", "never_", "un")
    hits = sorted(
        {
            str(r.get("type"))
            for r in rec.get("relationships") or []
            if any(n in str(r.get("type", "")).lower() for n in needles)
            and not str(r.get("type", "")).lower().startswith(negated)
        }
    )
    return not hits, f"forbidden relationship types present={hits}"


def relationship_type_present(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """At least one emitted relationship type contains one of the substrings."""
    needles = [str(n).lower() for n in args.get("types", [])]
    ok = any(
        any(n in str(r.get("type", "")).lower() for n in needles)
        for r in rec.get("relationships") or []
    )
    return (
        ok,
        f"looking for any of {needles} in {sorted({str(r.get('type')) for r in rec.get('relationships') or []})}",
    )


def no_self_relationships(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """No relationship has the same entity as source and target."""
    n = sum(
        1 for r in rec.get("relationships") or [] if str(r.get("source")) == str(r.get("target"))
    )
    return n == 0, f"self-relationships={n}"


def every_entity_has_relationship(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """Every emitted entity appears in at least one relationship."""
    ents = rec.get("entities") or []
    seen = {str(r.get("source")) for r in rec.get("relationships") or []} | {
        str(r.get("target")) for r in rec.get("relationships") or []
    }
    lonely = [e.get("name") for i, e in enumerate(ents) if str(i) not in seen]
    return not lonely, f"entities with no relationship={lonely[:3]}"


def justification_length(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Every relationship justification is between ``min`` and ``max`` characters."""
    lo, hi = int(args.get("min", 50)), int(args.get("max", 300))
    bad = [
        len(str(r.get("justification", "")))
        for r in rec.get("relationships") or []
        if not lo <= len(str(r.get("justification", ""))) <= hi
    ]
    return not bad, f"justification lengths out of {lo}-{hi}={bad[:4]}"


def justification_evidence_only(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """No deliberation, alternatives or notes-to-self in justifications."""
    markers = (
        "i think",
        "i believe",
        "alternatively",
        "perhaps",
        "note:",
        "note to self",
        "unclear",
        "not sure",
        "might be",
        "could be",
    )
    bad = [
        str(r.get("justification", ""))[:50]
        for r in rec.get("relationships") or []
        if any(m in str(r.get("justification", "")).lower() for m in markers)
    ]
    return not bad, f"deliberating justifications={bad[:2]}"


def description_min_length(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Descriptions of the named (or all) entities are at least ``min`` chars.

    Calibration 2026-09-24: applied to every entity this failed 9/16 models on
    minor entities the passage states one fact about - a 100-char description
    there would require invention. ``names`` restricts it to the major entity.
    """
    lo = int(args.get("min", 100))
    wanted = [str(n) for n in args.get("names", [])]
    ents = [e for e in rec.get("entities") or [] if not wanted or _matches(e, wanted)]
    short = [e.get("name") for e in ents if len(str(e.get("description", ""))) < lo]
    return not short, f"descriptions under {lo} chars={short[:3]}"


def confidence_in_band(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """The entity matching ``name`` has confidence within [lo, hi]."""
    needle, lo, hi = str(args.get("name", "")), float(args.get("min", 0)), float(args.get("max", 1))
    for e in rec.get("entities") or []:
        if _matches(e, [needle]):
            c = float(e.get("confidence") or 0)
            return lo <= c <= hi, f"{e.get('name')} confidence={c} (band {lo}-{hi})"
    return False, f"entity {needle!r} not found"


def aliases_include(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """The entity matching ``name`` (or any of ``names``) lists every expected alias, as written.

    A folded substring counts, and so does an expected alias used as the name.
    """
    needles = _wanted(args)
    want = [_straight(fold(str(a))) for a in args.get("aliases", [])]
    for e in rec.get("entities") or []:
        if _matches(e, needles):
            have = " | ".join([*_names(e), *(_straight(fold(a)) for a in _written_aliases(e))])
            missing = [a for a in want if a not in have]
            return not missing, f"{e.get('name')} missing aliases={missing}"
    return False, f"entity {needles} not found"


def aliases_exclude(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """No entity was given any of the forbidden strings as an alias (groups, null markers).

    ``name`` (or ``names``) limits it to the entities matching: a group's name
    is a wrong alias of one man and a right one of the group.
    """
    needles = _wanted(args)
    forbid = [_straight(fold(str(a))) for a in args.get("aliases", [])]
    hits = []
    for e in rec.get("entities") or []:
        if needles and not _matches(e, needles):
            continue
        al = [_straight(fold(a)) for a in _written_aliases(e)]
        hits += [f"{e.get('name')}:{a}" for a in al if any(f in a for f in forbid)]
    return not hits, f"forbidden aliases={hits[:3]}"


def types_within(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Every entity type the model wrote is one of the allowed ``types`` (:func:`_written_types`)."""
    allowed = {str(t).lower() for t in args.get("types", [])}
    bad = sorted({t for t in _written_types(rec) if t.strip().lower() not in allowed})
    return not bad, f"types outside {sorted(allowed)}={bad}"


_NUMBER_WORDS = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "eleven": "11",
    "twelve": "12",
    "thirteen": "13",
    "fourteen": "14",
    "fifteen": "15",
    "sixteen": "16",
    "seventeen": "17",
    "eighteen": "18",
    "nineteen": "19",
    "twenty": "20",
    "thirty": "30",
    "forty": "40",
    "fifty": "50",
    "sixty": "60",
    "seventy": "70",
    "eighty": "80",
    "ninety": "90",
    "hundred": "100",
}
_SUFFIXES = ("ians", "ian", "ing", "ed", "er", "es", "s", "ish", "ic", "al")
# Degree words carry no fact of their own: 'very strong' for a passage that
# says 'so strong' is paraphrase, not world knowledge (2026-10-01, B5 in chunks).
_INTENSIFIERS = frozenset(
    {
        "very",
        "quite",
        "rather",
        "extremely",
        "highly",
        "deeply",
        "truly",
        "really",
        "most",
        "somewhat",
        "too",
        "utterly",
        "fairly",
        "fervently",
        "intensely",
        "exceedingly",
        "remarkably",
        "particularly",
        "especially",
        "notably",
        "strongly",
    }
)


def _stem(word: str) -> str:
    """Crude stem so 'commanded' ~ 'commander', 'singing' ~ 'sang' (via prefix)."""
    w = _NUMBER_WORDS.get(word, word)
    for suf in _SUFFIXES:
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def _text_stems(text: str) -> set[str]:
    """Return the set of crude stems for every token in the passage text."""
    import re as _re

    return {_stem(w) for w in _re.findall(r"[a-z0-9]+", text.lower())}


def _value_supported(value: str, stems: set[str], raw_text: str) -> bool:
    """Return True when ``value`` is traceable to the passage.

    Verbatim match, or at least 60% of the significant tokens
    (number-normalised, crudely stemmed) share a 4-char prefix with a token
    in the text. So 'french' fails when nothing French-ish appears, and
    'military commander' fails when only 'commanded' is present (1 of 2
    tokens). Known limit: irregular verb forms (sang / singing) are not
    bridged; probe passages avoid relying on them.
    """
    import re as _re

    v = value.lower().strip()
    if not v or v in raw_text:
        return True
    toks = [_stem(w) for w in _re.findall(r"[a-z0-9]+", v) if w not in _INTENSIFIERS]
    sig = [w for w in toks if len(w) >= 3 and w not in {"the", "and", "of", "a", "an"}]
    if not sig:
        return True
    supported = sum(
        1
        for w in sig
        if any(s.startswith(w[:4]) or w.startswith(s[:4]) for s in stems if len(s) >= 3)
    )
    # Majority rule: a compound value survives one irregular verb ("wore" vs
    # "wears") or one reciprocal word ("father of <name in text>"), while a
    # value with NO support ("emperor", "french", "military commander" for a
    # passage that never mentions command) still fails.
    return supported / len(sig) >= 0.6


def property_values_from_text(rec: dict[str, Any], _: dict[str, Any]) -> tuple[bool, str]:
    """Every property value is traceable to the passage.

    Calibration 2026-09-23: the first version compared raw substrings and
    failed faithful paraphrase - 'sixteen' emitted as age=16, 'sang and
    danced' as talent=singing, 'commanded' as occupation=commander. Values
    are now compared on number-normalised stems with a 4-char prefix match,
    which still rejects genuine world-knowledge injection such as
    title=emperor for a passage that never mentions it. Calibration
    2026-10-01: degree words ('very strong' for 'so strong') are ignored,
    and the carrier variants of B5 scope the check to the probe's own
    entities with ``names`` like every other carrier variant: on the
    chunk's own cast the check caught 'hostess' and 'father', which are
    inference, not knowledge, and all three Claude rows failed both B5
    carrier probes on them in one run after passing in another.
    """
    raw_text = " ".join(str(s) for s in rec.get("sentences") or []).lower()
    stems = _text_stems(raw_text)
    wanted = [str(n) for n in _.get("names", [])]  # restrict to the probe's own entities when set
    bad = []
    for e in rec.get("entities") or []:
        if wanted and not _matches(e, wanted):
            continue
        for k, raw in _properties(e):
            if not _value_supported(str(raw), stems, raw_text):
                bad.append(f"{e.get('name')}.{k}={str(raw).lower()[:20]}")
    return not bad, f"property values not in text={bad[:3]}"


def _cast_entries(rec: dict[str, Any]) -> list[list[str]]:
    """Carrier cast as [[name, alias, ...], ...], lowercased."""
    return [
        [p.strip().lower() for p in entry.split("|") if p.strip()]
        for entry in rec.get("carrier_cast") or []
    ]


def carrier_coverage(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """At least ``min_fraction`` of the carrier's known cast was extracted.

    Guards the carrier tier against a model that copes with density by
    dropping the surrounding text: the probe's own entity may be found while
    the real chunk's people vanish.
    """
    cast = _cast_entries(rec)
    if not cast:
        return True, "no carrier cast declared"
    found = sum(1 for names in cast if any(_matches(e, names) for e in rec.get("entities") or []))
    frac = found / len(cast)
    lo = float(args.get("min_fraction", 0.6))
    return frac >= lo, f"carrier cast found {found}/{len(cast)} ({frac:.0%}, min {lo:.0%})"


def no_invention(rec: dict[str, Any], args: dict[str, Any]) -> tuple[bool, str]:
    """Every emitted entity is named in the input the model actually saw.

    Judged against the record's own sentences (probe passage plus carrier), so
    it needs no hand-maintained list: an entity is an invention when neither
    its name, an alias, nor any significant word of its name appears in the
    text. Calibration 2026-09-24: the first version compared against a
    name list derived from other checks and flagged the probe's own entities.
    """
    text = fold(" ".join(str(s) for s in rec.get("sentences") or []))
    extra = [e.get("name") for e in rec.get("entities") or [] if not _name_in(text, e)]
    return not extra, f"entities not named in the input={extra[:4]}"


# --------------------------------------------------------------------------
# scorer
# --------------------------------------------------------------------------


class ProbeScorer:
    """Evaluate every probe's checks; headline = tier-weighted pass rate."""

    version: int = PROBE_SCORER_VERSION

    CHECKS: ClassVar[dict[str, Check]] = {
        "finish_stop": finish_stop,
        "not_loop_aborted": not_loop_aborted,
        "entity_count": entity_count,
        "entity_count_matching": entity_count_matching,
        "no_entity_matching": no_entity_matching,
        "entities_present": entities_present,
        "property_key_unique_per_entity": property_key_unique_per_entity,
        "property_count_per_entity": property_count_per_entity,
        "relationship_count": relationship_count,
        "relationship_count_pair": relationship_count_pair,
        "relationship_count_matching": relationship_count_matching,
        "no_duplicate_relationships": no_duplicate_relationships,
        "no_invalid_relationship_indices": no_invalid_relationship_indices,
        "output_tokens_ratio": output_tokens_ratio,
        "only_format_lines": only_format_lines,
        "all_lines_parse": all_lines_parse,
        "refs_in_bounds": refs_in_bounds,
        "refs_name_entity": refs_name_entity,
        "rel_refs_contain_both": rel_refs_contain_both,
        "relationship_type_absent": relationship_type_absent,
        "relationship_type_present": relationship_type_present,
        "no_self_relationships": no_self_relationships,
        "every_entity_has_relationship": every_entity_has_relationship,
        "justification_length": justification_length,
        "justification_evidence_only": justification_evidence_only,
        "description_min_length": description_min_length,
        "confidence_in_band": confidence_in_band,
        "aliases_include": aliases_include,
        "aliases_exclude": aliases_exclude,
        "types_within": types_within,
        "property_values_from_text": property_values_from_text,
        "carrier_coverage": carrier_coverage,
        "no_invention": no_invention,
    }

    def score(self, output: RawOutput, fixture: Any) -> ScoreResult:
        """Score every probe record against its checks.

        ``fixture`` is the list of :class:`Probe` objects (checks live there);
        ``output.extras["probes"]`` holds the per-probe records.
        """
        selected = set((output.extras or {}).get("selected_ids") or [])
        # When the run was restricted with `only`, score only what ran: a probe
        # that was never attempted is not a failure. Calibration 2026-09-24: the
        # section-H sweep reported 4/85 because 64 unattempted probes counted
        # as fails.
        probes = {p.id: p for p in (fixture or []) if not selected or p.id in selected}
        records = {r.get("id"): r for r in (output.extras or {}).get("probes", [])}

        verdicts: list[dict[str, Any]] = []
        by_section: dict[str, dict[str, list[bool]]] = {}
        weighted_pass = weighted_total = 0.0

        for pid, probe in probes.items():
            rec = records.get(pid)
            details: list[str] = []
            if rec is None or rec.get("error"):
                passed = False
                details.append(f"no result: {rec.get('error') if rec else 'missing'}")
            elif rec.get("finish_reason", "stop") != "stop" or rec.get("aborted_by_loop"):
                # Completion gate. A run cut off at the token budget or by the
                # loop detector produced a partial answer, and several checks
                # pass vacuously on partial output ("no forbidden entity" when
                # there are no entities at all). Calibration 2026-09-24: GPT-OSS
                # "passed" 5 of 8 hard probes this way. Incomplete = fail.
                passed = False
                details.append(
                    f"did not complete: finish_reason={rec.get('finish_reason')} "
                    f"aborted_by_loop={bool(rec.get('aborted_by_loop'))}"
                )
            else:
                passed = True
                for check in probe.checks:
                    fn = self.CHECKS[check["type"]]
                    ok, why = fn(rec, check)
                    details.append(f"{'PASS' if ok else 'FAIL'} {check['type']}: {why}")
                    passed = passed and ok
            w = TIER_WEIGHTS.get(probe.tier, 1)
            weighted_total += w
            weighted_pass += w if passed else 0
            by_section.setdefault(probe.section, {}).setdefault(probe.tier, []).append(passed)
            verdicts.append(
                {
                    "id": pid,
                    "probe": probe.probe,
                    "section": probe.section,
                    "tier": probe.tier,
                    "passed": passed,
                    "details": details,
                }
            )

        headline = (weighted_pass / weighted_total * 100.0) if weighted_total else 0.0
        section_rates = {
            sec: {tier: (sum(v) / len(v) * 100.0 if v else None) for tier, v in tiers.items()}
            for sec, tiers in by_section.items()
        }
        return ScoreResult(
            headline_score=headline,
            metrics={
                "probe_scorer_version": self.version,
                "probes_total": len(probes),
                "probes_passed": sum(1 for v in verdicts if v["passed"]),
                "section_rates": section_rates,
                "verdicts": verdicts,
            },
        )


def rescore(row: Any, probes: list[Any]) -> ScoreResult:
    """Re-apply the current checkers to a saved result row's raw records.

    Lets a checker fix, or a re-tier, be evaluated against every model in
    seconds instead of re-running the LLMs for hours. Requires the row to
    carry ``extras["probes"]`` (rows written before 2026-09-23 do not).
    """
    extras = getattr(row, "extras", None) or {}
    raw = RawOutput(
        entities=[],
        relationships=[],
        latency_ms=0,
        input_tokens=0,
        output_tokens=0,
        error=None,
        extras=extras,
    )
    return ProbeScorer().score(raw, probes)


__all__ = [
    "FOLD_DROPPED_CATEGORIES",
    "PROBE_SCORER_VERSION",
    "TIER_WEIGHTS",
    "ProbeScorer",
    "drop_format_characters",
    "fold",
    "rescore",
    "word_breaks_as_spaces",
]
