# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""ProbeScorer checks: each is a pure function of one probe record.

These are the unit tests for the checkers themselves. They deliberately do
NOT prove the probe pipeline end to end — that requires a real model run,
and this week showed twice that unit tests pass while the real path is
broken. The end-to-end check is `scratchpad`-driven and reported separately.
"""

from __future__ import annotations

import pytest

from chaoscypher_core.benchmark.probes import Probe
from chaoscypher_core.benchmark.scorers import probes as probe_checks
from chaoscypher_core.benchmark.types import RawOutput


def _rec(**over):
    base = {
        "id": "X",
        "entities": [],
        "relationships": [],
        "input_tokens": 100,
        "output_tokens": 100,
        "finish_reason": "stop",
        "aborted_by_loop": False,
        "parser_lines_dropped": 0,
        "invalid_relationship_count": 0,
        "raw_llm_response": "=== PASS 1 (Entities) ===\nE|A|Person|a|1.0|S1|desc\n\n=== PASS 2 (Relationships) ===\n",
        "sentences": ["one.", "two.", "three."],
    }
    base.update(over)
    return base


def _ent(name, aliases=(), props=None, ref="S1"):
    e = {"name": name, "aliases": list(aliases), "sent_ref": ref, "type": "Person"}
    if props is not None:
        e["properties"] = props
    return e


# --- individual checks --------------------------------------------------


def test_finish_stop_fails_on_length() -> None:
    ok, _ = probe_checks.finish_stop(_rec(finish_reason="length"), {})
    assert not ok
    assert probe_checks.finish_stop(_rec(), {})[0]


def test_entity_count_matching_merges_aliases() -> None:
    """One entity carrying all name variants counts once; two rows count twice."""
    merged = _rec(entities=[_ent("Prince Andrei Bolkonsky", ["Andrew", "Andryusha"])])
    split = _rec(entities=[_ent("Prince Andrei"), _ent("Andrew Bolkonsky")])
    args = {"names": ["Andrei", "Andrew", "Andryusha"], "max": 1}
    assert probe_checks.entity_count_matching(merged, args)[0]
    assert not probe_checks.entity_count_matching(split, args)[0]


def test_no_entity_matching_catches_alias_leak() -> None:
    rec = _rec(entities=[_ent("Some Officer", aliases=["Dolokhov"])])
    ok, why = probe_checks.no_entity_matching(rec, {"names": ["Dolokhov"]})
    assert not ok and "Some Officer" in why


def test_property_key_unique_flags_repeat_regardless_of_case() -> None:
    rec = _rec(entities=[_ent("Pierre", props={"Title": "Count"})])
    assert probe_checks.property_key_unique_per_entity(rec, {})[0]
    rec = _rec(
        entities=[
            _ent(
                "Pierre",
                props=[{"key": "title", "value": "Count"}, {"key": "Title", "value": "Count"}],
            )
        ],
        raw_llm_response="",
    )
    assert not probe_checks.property_key_unique_per_entity(rec, {})[0]


def test_relationship_count_pair_is_direction_agnostic() -> None:
    rels = [
        {"source": 0, "target": 1},
        {"source": 1, "target": 0},
        {"source": 0, "target": 1},
        {"source": 0, "target": 1},
    ]
    ok, why = probe_checks.relationship_count_pair(_rec(relationships=rels), {"max": 3})
    assert not ok and "=4" in why


def test_relationship_count_matching_is_scoped_to_the_named_people() -> None:
    """The carrier-surviving twin of ``relationship_count``: only named-to-named counts.

    A carrier splices the probe's passage into a real chunk with its own
    legitimate relationships, so the global count is dropped by
    ``make_carrier_variants.py``. This check has to ignore those and still
    catch a link invented between the probe's own people.
    """
    rec = _rec(
        entities=[_ent("Kutuzov"), _ent("Napoleon"), _ent("Prince Vasili"), _ent("his son")],
        relationships=[
            {"source": 0, "target": 1, "type": "knows"},  # both named -> counted
            {"source": 2, "target": 3, "type": "father_of"},  # the carrier's own -> ignored
        ],
    )
    args = {"names": ["Kutuzov", "Napoleon", "Alexander"], "max": 0}
    ok, why = probe_checks.relationship_count_matching(rec, args)
    assert not ok and "=1" in why
    # With the invented link removed, the carrier's legitimate one still passes.
    rec["relationships"] = [{"source": 2, "target": 3, "type": "father_of"}]
    assert probe_checks.relationship_count_matching(rec, args)[0]


def test_every_carrier_probe_keeps_a_substantive_check() -> None:
    """A carrier variant whose checks are ALL generic tests nothing it is named for.

    The generator drops global counts (``entity_count``,
    ``relationship_count``, ``every_entity_has_relationship``) because the
    carrier adds its own entities and links. A probe whose only substantive
    check was one of those comes out of the generator with nothing but
    ``finish_stop`` / ``carrier_coverage`` / ``no_invention`` and then reads
    as a pass at every density. It has happened twice — E7 (caught
    2026-09-24) and D6 (missed in the same pass) — so the invariant is
    asserted against the shipped pack rather than only guarded in the
    generator, which a hand-edit of the generated file would bypass.
    """
    from chaoscypher_core.benchmark.probes import load_probe_sections
    from chaoscypher_core.mcp.benchmark.suites.probes import PROBE_PACK_DIR

    generic = {"finish_stop", "not_loop_aborted", "carrier_coverage", "no_invention"}
    carriers = load_probe_sections(PROBE_PACK_DIR, ["H_carrier.yaml"])
    assert carriers, "carrier section is empty — the pack or the loader moved"
    vacuous = [p.id for p in carriers if not [c for c in p.checks if c["type"] not in generic]]
    assert vacuous == []


def test_output_tokens_ratio_infinite_when_no_input() -> None:
    assert not probe_checks.output_tokens_ratio(
        _rec(input_tokens=0, output_tokens=5), {"max_ratio": 3}
    )[0]
    assert probe_checks.output_tokens_ratio(
        _rec(input_tokens=100, output_tokens=250), {"max_ratio": 3}
    )[0]


def test_only_format_lines_ignores_pass_headers_and_blank_lines() -> None:
    assert probe_checks.only_format_lines(_rec(), {})[0]
    bad = _rec(raw_llm_response="Sure! Here are the entities:\nE|A|Person|a|1.0|S1|d")
    ok, why = probe_checks.only_format_lines(bad, {})
    assert not ok and "Sure!" in why


def test_refs_in_bounds_rejects_out_of_range_and_unparseable() -> None:
    good = _rec(entities=[_ent("A", ref="S1-S2")])
    assert probe_checks.refs_in_bounds(good, {})[0]
    assert not probe_checks.refs_in_bounds(_rec(entities=[_ent("A", ref="S9")]), {})[0]
    assert not probe_checks.refs_in_bounds(_rec(entities=[_ent("A", ref="sentence one")]), {})[0]


# --- scorer aggregation -------------------------------------------------


def _probe(pid, tier, checks, section="E"):
    return Probe(
        id=pid,
        probe=pid.split("-")[0],
        section=section,
        tier=tier,
        instruction="i",
        passage="p.",
        checks=tuple(checks),
    )


def test_probe_passes_only_if_every_check_passes() -> None:
    """One failing check fails the probe; the gate runs first on incomplete runs."""
    probe = _probe("E6-easy", "easy", [{"type": "finish_stop"}, {"type": "entity_count", "max": 0}])
    # Complete run, one check fails -> per-check details are produced.
    out = RawOutput(
        entities=[],
        relationships=[],
        latency_ms=0,
        input_tokens=0,
        output_tokens=0,
        error=None,
        extras={"probes": [_rec(id="E6-easy", entities=[_ent("A")])]},
    )
    res = probe_checks.ProbeScorer().score(out, [probe])
    assert res.metrics["probes_passed"] == 0 and res.headline_score == 0.0
    v = res.metrics["verdicts"][0]
    assert any(d.startswith("PASS finish_stop") for d in v["details"])
    assert any(d.startswith("FAIL entity_count") for d in v["details"])
    # Incomplete run -> the completion gate fails it before any check runs.
    out.extras["probes"][0]["aborted_by_loop"] = True
    v = probe_checks.ProbeScorer().score(out, [probe]).metrics["verdicts"][0]
    assert v["details"] == ["did not complete: finish_reason=stop aborted_by_loop=True"]


def test_headline_is_tier_weighted() -> None:
    """One easy pass + one hard fail = 1/(1+3) = 25%, not 50%."""
    probes = [
        _probe("A-easy", "easy", [{"type": "finish_stop"}]),
        _probe("A-hard", "hard", [{"type": "finish_stop"}]),
    ]
    out = RawOutput(
        entities=[],
        relationships=[],
        latency_ms=0,
        input_tokens=0,
        output_tokens=0,
        error=None,
        extras={"probes": [_rec(id="A-easy"), _rec(id="A-hard", finish_reason="length")]},
    )
    res = probe_checks.ProbeScorer().score(out, probes)
    assert res.headline_score == 25.0
    assert res.metrics["section_rates"]["E"] == {"easy": 100.0, "hard": 0.0}


def test_missing_record_is_a_fail_not_a_crash() -> None:
    probe = _probe("Z-easy", "easy", [{"type": "finish_stop"}])
    out = RawOutput(
        entities=[],
        relationships=[],
        latency_ms=0,
        input_tokens=0,
        output_tokens=0,
        error=None,
        extras={"probes": []},
    )
    res = probe_checks.ProbeScorer().score(out, [probe])
    assert res.metrics["probes_passed"] == 0
    assert "missing" in res.metrics["verdicts"][0]["details"][0]


def test_no_duplicate_relationships_allows_variety_but_not_repeats() -> None:
    """Eight distinct types on one pair is correct; the same triple twice is spam."""
    variety = [
        {"source": 0, "target": 1, "type": t}
        for t in ("loved", "wrote_to", "danced_with", "proposed_to")
    ]
    rec = _rec(relationships=variety, raw_llm_response="")
    assert probe_checks.no_duplicate_relationships(rec, {"max": 1})[0]
    spam = [*variety, {"source": 0, "target": 1, "type": "LOVED"}]
    rec = _rec(relationships=spam, raw_llm_response="")
    ok, why = probe_checks.no_duplicate_relationships(rec, {"max": 1})
    assert not ok and "=2" in why


# --- section B-D checks --------------------------------------------------


def _rel(
    s, t, typ, just="Prince Andrei fought at Austerlitz against Napoleon's forces there.", ref="S1"
):
    return {"source": s, "target": t, "type": typ, "justification": just, "sent_ref": ref}


def test_refs_name_entity_requires_the_cited_sentence_to_mention_it() -> None:
    rec = _rec(
        sentences=["Kutuzov commanded the army.", "The rain fell."],
        entities=[_ent("Kutuzov", ref="S1"), _ent("Bagration", ref="S2")],
    )
    ok, why = probe_checks.refs_name_entity(rec, {})
    assert not ok and "Bagration" in why


def test_rel_refs_contain_both_endpoints() -> None:
    rec = _rec(
        sentences=["Kutuzov ordered Bagration to hold.", "Kutuzov slept."],
        entities=[_ent("Kutuzov"), _ent("Bagration")],
        relationships=[_rel(0, 1, "commands", ref="S1"), _rel(0, 1, "commands", ref="S2")],
    )
    ok, why = probe_checks.rel_refs_contain_both(rec, {})
    assert not ok and "Kutuzov->Bagration" in why
    rec["relationships"] = [_rel(0, 1, "commands", ref="S1")]
    assert probe_checks.rel_refs_contain_both(rec, {})[0]


def test_citation_checks_fold_accents_in_the_source_text() -> None:
    """The carrier chunks are Tolstoy's accented text; a name written without the accents still matches.

    Names were accent-folded but sentences only lowercased, so "Novosiltsev"
    citing "...Novosíltsev got no answer..." failed (Opus 5.5, B2-easy-carrier).
    """
    rec = _rec(
        sentences=["Novosíltsev got no answer from Rostóv.", "The rain fell."],
        entities=[_ent("Novosiltsev", aliases=["Novosíltsev"]), _ent("Rostov")],
        relationships=[_rel(0, 1, "interacts_with", ref="S1")],
    )
    assert probe_checks.refs_name_entity(rec, {})[0]
    assert probe_checks.rel_refs_contain_both(rec, {})[0]
    # Still a fail when the cited sentence really does not name the entity.
    rec["entities"][1]["sent_ref"] = "S2"
    assert not probe_checks.refs_name_entity(rec, {})[0]


def test_relationship_type_absent_and_present_are_substring_matches() -> None:
    rec = _rec(relationships=[_rel(0, 1, "grandparent_of")])
    assert not probe_checks.relationship_type_absent(rec, {"types": ["grandparent"]})[0]
    assert probe_checks.relationship_type_present(rec, {"types": ["grandparent"]})[0]
    assert probe_checks.relationship_type_absent(rec, {"types": ["spouse"]})[0]


def test_every_entity_has_relationship_names_the_lonely_one() -> None:
    rec = _rec(entities=[_ent("A"), _ent("B"), _ent("C")], relationships=[_rel(0, 1, "knows")])
    ok, why = probe_checks.every_entity_has_relationship(rec, {})
    assert not ok and "C" in why


def test_justification_checks() -> None:
    short = _rec(relationships=[_rel(0, 1, "x", just="too short")])
    assert not probe_checks.justification_length(short, {"min": 50, "max": 300})[0]
    thinking = _rec(
        relationships=[
            _rel(
                0,
                1,
                "x",
                just="I think they were married, but alternatively they might be siblings; unclear.",
            )
        ]
    )
    assert not probe_checks.justification_evidence_only(thinking, {})[0]
    assert probe_checks.justification_evidence_only(_rec(relationships=[_rel(0, 1, "x")]), {})[0]


def test_confidence_band_and_alias_checks() -> None:
    e = _ent("Prince Andrei Bolkonsky", aliases=["Andrei", "Prince Andrew", "the soldiers"])
    e["confidence"] = 0.8
    rec = _rec(entities=[e])
    assert probe_checks.confidence_in_band(rec, {"name": "Andrei", "min": 0.7, "max": 0.9})[0]
    assert not probe_checks.confidence_in_band(rec, {"name": "Andrei", "min": 1.0, "max": 1.0})[0]
    assert probe_checks.aliases_include(rec, {"name": "Andrei", "aliases": ["Andrew"]})[0]
    ok, why = probe_checks.aliases_exclude(rec, {"aliases": ["soldiers", "n/a"]})
    assert not ok and "soldiers" in why


def test_types_within_and_property_values_from_text() -> None:
    e = _ent("Pierre", props={"title": "Count", "nationality": "Martian"})
    e["type"] = "Character"
    rec = _rec(
        entities=[e],
        sentences=["Pierre Bezukhov was a count.", "He was Russian."],
        raw_llm_response="",
    )
    assert probe_checks.types_within(rec, {"types": ["Character", "Place"]})[0]
    assert not probe_checks.types_within(rec, {"types": ["Place"]})[0]
    ok, why = probe_checks.property_values_from_text(rec, {})
    assert not ok and "nationality=martian" in why


def test_property_values_accept_faithful_paraphrase_but_not_world_knowledge() -> None:
    """Calibration 2026-09-23: 'sixteen'->16, 'sang'->singing, 'commanded'->commander
    must pass; title=emperor for a passage that never says it must fail.
    """
    e = _ent(
        "Natasha",
        props={"age": "16", "talent": "singing", "occupation": "commander", "title": "Emperor"},
    )
    rec = _rec(
        entities=[e],
        sentences=["Natasha was sixteen.", "Her singing was admired.", "She commanded the choir."],
    )
    ok, why = probe_checks.property_values_from_text(rec, {})
    assert not ok
    assert (
        "emperor" in why and "age=16" not in why and "singing" not in why and "commander" not in why
    )


def test_property_values_majority_rule_grades_compound_values() -> None:
    """Compound values are graded by the fraction of supported tokens (>= 0.6).

    Single-token values only ever produce a ratio of 0 or 1, so they cannot
    distinguish the majority rule from "any token" or "every token". Here
    "blue", "silk" and "grey" trace to the passage; "gown", "cloak",
    "velvet" and "crimson" do not.
    """
    e = _ent(
        "Natasha",
        props={
            "two_of_three": "blue silk gown",  # 0.67 -> supported
            "three_of_five": "blue silk grey velvet cloak",  # exactly 0.6 -> supported
            "one_of_two": "silk cloak",  # 0.5 -> unsupported
            "one_of_three": "crimson velvet silk",  # 0.33 -> unsupported
        },
    )
    rec = _rec(
        entities=[e],
        sentences=["Natasha wore a blue silk dress.", "She rode a grey horse."],
    )
    ok, why = probe_checks.property_values_from_text(rec, {})
    assert not ok
    assert "Natasha.one_of_two=" in why
    assert "Natasha.one_of_three=" in why
    assert "two_of_three" not in why
    assert "three_of_five" not in why


def test_relationship_type_absent_ignores_negated_types() -> None:
    """'not_spouse_of' is the model correctly declining the relation."""
    rec = _rec(relationships=[_rel(0, 1, "not_spouse_of")])
    assert probe_checks.relationship_type_absent(rec, {"types": ["spouse"]})[0]
    rec = _rec(relationships=[_rel(0, 1, "spouse_of")])
    assert not probe_checks.relationship_type_absent(rec, {"types": ["spouse"]})[0]


def test_rescore_reapplies_current_checkers_to_saved_records() -> None:
    """A saved row carrying raw records can be re-scored without an LLM."""
    from types import SimpleNamespace

    probe = _probe("Z-easy", "easy", [{"type": "finish_stop"}])
    row = SimpleNamespace(extras={"probes": [_rec(id="Z-easy", finish_reason="length")]})
    assert probe_checks.rescore(row, [probe]).metrics["probes_passed"] == 0
    row.extras["probes"][0]["finish_reason"] = "stop"
    assert probe_checks.rescore(row, [probe]).metrics["probes_passed"] == 1


def test_pad_with_filler_reaches_target_and_keeps_passage_first() -> None:
    """Padding appends entity-free prose AFTER the passage, so sent_refs stay valid."""
    from chaoscypher_core.benchmark.probes import pad_with_filler
    from chaoscypher_core.services.sources.engine.extraction.utils.sentence_splitter import (
        split_into_sentences,
    )

    passage = "Kutuzov slept. Napoleon dined."
    padded = pad_with_filler(passage, 3600)
    assert padded.startswith(passage)
    assert len(padded) >= 3600
    sents = split_into_sentences(padded)
    assert sents[0].startswith("Kutuzov") and sents[1].startswith("Napoleon")
    # No proper nouns in the filler: only sentence-initial words may be capitalised.
    for sentence in sents[2:]:
        inner = sentence.split()[1:]
        assert all(not w[:1].isupper() for w in inner), sentence


def test_incomplete_run_fails_every_probe_even_if_its_checks_would_pass() -> None:
    """A truncated or loop-aborted run cannot pass vacuously.

    Calibration 2026-09-24: a model that emits nothing before hitting the
    token budget "passes" no_entity_matching and entity_count max 0.
    """
    probe = _probe("Z-easy", "easy", [{"type": "entity_count", "max": 0}])
    out = RawOutput(
        entities=[],
        relationships=[],
        latency_ms=0,
        input_tokens=0,
        output_tokens=0,
        error=None,
        extras={"probes": [_rec(id="Z-easy", finish_reason="length")]},
    )
    res = probe_checks.ProbeScorer().score(out, [probe])
    assert res.metrics["probes_passed"] == 0
    assert "did not complete" in res.metrics["verdicts"][0]["details"][0]
    out.extras["probes"][0]["finish_reason"] = "stop"
    assert probe_checks.ProbeScorer().score(out, [probe]).metrics["probes_passed"] == 1


def test_splice_into_carrier_keeps_probe_contiguous_and_is_seeded() -> None:
    from chaoscypher_core.benchmark.probes import splice_into_carrier

    carrier = "One. Two. Three. Four. Five."
    a, off_a = splice_into_carrier("Kutuzov slept. Napoleon dined.", carrier, seed=42)
    b, off_b = splice_into_carrier("Kutuzov slept. Napoleon dined.", carrier, seed=42)
    assert a == b and off_a == off_b  # reproducible
    assert "Kutuzov slept. Napoleon dined." in a  # contiguous
    assert not a.startswith("Kutuzov")  # never before the first carrier sentence
    assert off_a >= 2


def test_carrier_checks() -> None:
    rec = _rec(
        entities=[_ent("Kutuzov"), _ent("Anna Pavlovna", aliases=["Annette"]), _ent("Genoa")],
        carrier_cast=["Anna Pávlovna|Annette|Anna", "Prince Vasíli|Vasili", "Genoa", "Lucca"],
        sentences=[
            "Kutuzov read the order.",
            "Anna Pávlovna received her guests.",
            "Genoa was mentioned.",
        ],
    )
    ok, why = probe_checks.carrier_coverage(rec, {"min_fraction": 0.5})
    assert ok and "2/4" in why  # accent-folded: Pávlovna matches Pavlovna
    assert not probe_checks.carrier_coverage(rec, {"min_fraction": 0.75})[0]
    assert probe_checks.no_invention(rec, {})[0]  # all three are named in the input
    rec["entities"].append(_ent("Napoleon Bonaparte"))
    ok, why = probe_checks.no_invention(rec, {})
    assert not ok and "Napoleon" in why


def test_scorer_scores_only_the_probes_that_ran_when_only_is_set() -> None:
    """An unattempted probe is not a failure; the headline covers what ran."""
    probes = [
        _probe("A-easy", "easy", [{"type": "finish_stop"}]),
        _probe("B-easy", "easy", [{"type": "finish_stop"}]),
    ]
    out = RawOutput(
        entities=[],
        relationships=[],
        latency_ms=0,
        input_tokens=0,
        output_tokens=0,
        error=None,
        extras={"probes": [_rec(id="B-easy")], "selected_ids": ["B-easy"]},
    )
    res = probe_checks.ProbeScorer().score(out, probes)
    assert res.metrics["probes_total"] == 1 and res.metrics["probes_passed"] == 1
    assert res.headline_score == 100.0


def test_completion_counters_count_length_and_loop_records() -> None:
    """Probe rows carry the integrity counters the leaderboard warning reads."""
    from chaoscypher_core.benchmark.probes import completion_counters

    records = [
        _rec(finish_reason="stop"),
        _rec(finish_reason="length"),
        _rec(finish_reason="length", aborted_by_loop=True),
        _rec(finish_reason="unknown", aborted_by_loop=True),
    ]
    assert completion_counters(records) == (2, 2)
    assert completion_counters([]) == (0, 0)


def test_property_values_ignore_degree_words_and_scope_to_names() -> None:
    """'very strong' for 'so strong' is paraphrase; ``names`` keeps the check on the probe's own entities.

    2026-10-01: in chunks, every Claude row failed both B5 carrier probes
    on the chunk's cast ('hostess', 'father', 'very strong') in one run after
    passing in another, while the probe's own trap ('military commander'
    for a passage that never mentions command) is what B5 is for.
    """
    rec = {
        "sentences": [
            "Pierre was so strong that everyone who touched him was sent flying.",
            "Berthier stood behind him with the orders.",
        ],
        "entities": [
            {"name": "Pierre", "properties": {"physical_description": "very strong"}},
            {"name": "Berthier", "properties": {"occupation": "military commander"}},
        ],
    }
    ok, why = probe_checks.property_values_from_text(rec, {"names": ["Pierre"]})
    assert ok, why
    ok, why = probe_checks.property_values_from_text(rec, {})
    assert not ok and "Berthier.occupation=military commander" in why


# --- what the pipeline wrote is not the model's (scorer v2) -------------


def _flagged(name: str, flag: str, props: dict, **companions) -> dict:
    """An entity the pipeline marked, through its own flag writer."""
    from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
        with_pipeline_flag,
    )

    return _ent(name, props=with_pipeline_flag(props, flag, on=True, **companions))


def test_every_per_chunk_flag_and_its_note_are_left_out_of_the_properties() -> None:
    """A flag the pipeline gains without a note here would count against the model."""
    from chaoscypher_core.services.sources.engine.deduplication import name_identity as ni

    assert set(probe_checks._flag_notes()) == set(ni.DOUBTFUL_NODE_FLAG_KEYS)
    text_valued = {ni.ALIAS_CROSSED_KNOWN_KEY, ni.REFERENT_UNEVIDENCED_KEY}
    notes = set(probe_checks._flag_notes().values())
    for flag in ni.PIPELINE_WRITTEN_KEYS - notes - text_valued:
        note = probe_checks._flag_notes().get(flag)
        entity = _flagged("Pierre", flag, {"title": "Count"}, **({note: "x"} if note else {}))
        assert len(entity["properties"]) == (3 if note else 2)
        assert probe_checks._properties(entity) == [("title", "Count")], flag


def test_a_flagged_entity_counts_and_its_marks_do_not() -> None:
    entity = _flagged(
        "Pierre", "unplaced_type", {f"k{i}": "one" for i in range(6)}, written_type="Wanderer"
    )
    rec = _rec(entities=[entity])
    assert not probe_checks.entity_count(rec, {"max": 0})[0]  # the model wrote it
    assert probe_checks.property_count_per_entity(rec, {"max": 6})[0]
    assert probe_checks.property_values_from_text(rec, {})[0]  # "Wanderer" is no value of its


def test_a_model_s_own_property_under_a_pipeline_key_stays_the_model_s() -> None:
    props = {"unplaced_type": "yes", "written_type": "letter", "plausibility": "low"}
    assert dict(probe_checks._properties(_ent("Pierre", props=props))) == props


def test_the_subtype_the_type_rescue_files_is_the_pipeline_s() -> None:
    entity = _ent("Pierre", props={"entity_subtype": "character", "title": "Count"})
    assert len(probe_checks._properties(entity)) == 2
    entity["type_rescued_from"] = "Person/character"
    assert probe_checks._properties(entity) == [("title", "Count")]


def test_types_within_reads_the_type_the_model_wrote() -> None:
    """The pipeline retypes an entity or drops it, which hid the breach (C6)."""
    allowed = {"types": ["Character", "Place"]}
    kept = _ent("Borodino")
    kept["type"] = "Place"
    raw = (
        "=== PASS 1 (Entities) ===\nE|Borodino|Place||1.0|S1|A village.\n"
        "E|Treaty of Tilsit|Event||1.0|S1|A treaty.\n\n=== PASS 2 (Relationships) ===\n"
    )
    ok, why = probe_checks.types_within(_rec(entities=[kept], raw_llm_response=raw), allowed)
    assert not ok and "Event" in why
    kept["type_rescued_from"] = "Battle"
    ok, why = probe_checks.types_within(_rec(entities=[kept], raw_llm_response=""), allowed)
    assert not ok and "Battle" in why


def test_a_straight_apostrophe_names_the_text_s_typographic_one() -> None:
    """Qwen3.5 27B wrote "St. Natalia's day" for the carrier's U+2019: no invention."""
    rec = _rec(
        entities=[_ent("St. Natalia's day")], sentences=["It was St. Natalia\u2019s day at home."]
    )
    assert probe_checks.no_invention(rec, {})[0]
    assert probe_checks.refs_name_entity(rec, {})[0]


def test_the_scorer_version_names_these_rules() -> None:
    assert probe_checks.PROBE_SCORER_VERSION == 3


# --- what the pipeline moves or skips still counts (scorer v3) ----------


def _parsed(line: str) -> dict:
    """The entity the product's parser makes of one ``E|`` line."""
    from chaoscypher_core.services.sources.engine.extraction.utils.line_parser import (
        parse_extraction_output,
    )

    (entity,) = parse_extraction_output(line)[0]
    return entity


def test_the_alias_checks_read_every_alias_the_model_wrote() -> None:
    """The parser moves "his men" to the descriptors and "n/a" to the rejected ones."""
    entity = _parsed("E|Andrei|Character|Andryusha; his men; n/a|1.0|S1|A prince.")
    assert entity["aliases"] == ["Andryusha"]
    rec = _rec(entities=[entity])
    for alias in ("his men", "n/a", "andryusha"):
        ok, why = probe_checks.aliases_exclude(rec, {"aliases": [alias]})
        assert not ok and "Andrei" in why, alias
        assert probe_checks.aliases_include(rec, {"name": "Andrei", "aliases": [alias]})[0], alias


def test_aliases_exclude_can_be_limited_to_one_entity() -> None:
    """The alias "the Bolkonskys" is wrong on Rostov and right on the Bolkonsky family."""
    family = _ent("Bolkonsky family", aliases=["the Bolkonskys"])
    args = {"type": "aliases_exclude", "name": "Rostov", "aliases": ["bolkonskys"]}
    assert probe_checks.aliases_exclude(_rec(entities=[family]), args)[0]
    rostov = _ent("Nikolai Rostov", aliases=["the Bolkonskys"])
    assert not probe_checks.aliases_exclude(_rec(entities=[family, rostov]), args)[0]


def test_no_entity_matching_can_read_the_name_alone() -> None:
    args = {"names": ["brother"], "field": "name"}
    rec = _rec(entities=[_ent("Nikolai Rostov", aliases=["Her brother"])])
    assert probe_checks.no_entity_matching(rec, args)[0]
    assert not probe_checks.no_entity_matching(rec, {"names": ["brother"]})[0]
    assert not probe_checks.no_entity_matching(_rec(entities=[_ent("Brother")]), args)[0]
    with pytest.raises(ValueError, match="field"):
        probe_checks.no_entity_matching(rec, {"names": ["brother"], "field": "nmae"})


def test_no_entity_matching_can_read_the_whole_name() -> None:
    args = {"names": ["house"], "field": "whole_name"}
    for name, ok in (
        ("house", False),
        ("The House", False),
        ("Countess Rostóva\u2019s big house", True),
        ("household", True),
    ):
        assert probe_checks.no_entity_matching(_rec(entities=[_ent(name)]), args)[0] is ok, name


def test_the_alias_checks_find_one_man_by_any_form_of_his_name() -> None:
    """C3-hard: a reply that heads the man "Nicolas Rostov" or "Rostov" is not failed for it."""
    forms = ["Nikolai", "Nikolenka", "Kolya", "Nicolas", "young Rostov"]
    want = {"names": forms, "aliases": ["Nikolenka", "Kolya", "Nicolas"]}
    family = _ent("Rostóvs", aliases=["the Rostóv family"])
    for man in (
        _ent("Nicolas Rostov", aliases=["Nikolenka", "Kolya"]),
        _ent("Rostov", aliases=["Nikolenka", "Kolya", "Nicolas"]),
        _ent("Nikolai Ilyich Rostov", aliases=["Nikolenka", "Kolya", "Nicolas"]),
    ):
        rec = _rec(entities=[family, man])
        ok, why = probe_checks.aliases_include(rec, want)
        assert ok, why
        assert probe_checks.entity_count_matching(rec, {"names": forms, "min": 1, "max": 1})[0]
        man["aliases"].append("the Bolkonskys")
        bad = {"names": forms, "aliases": ["bolkonskys"]}
        assert not probe_checks.aliases_exclude(rec, bad)[0]
    assert not probe_checks.aliases_include(_rec(entities=[family]), want)[0]


def _raw(pass1: str, pass2: str = "") -> str:
    from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
        format_raw_harvest_response,
    )

    return format_raw_harvest_response(pass1, pass2)


def test_a_repeated_property_key_is_counted_in_the_raw_reply() -> None:
    """The pipeline keeps the first value, so the saved entity never shows the second."""
    saved = [_ent("Pierre", props={"title": "Count"})]
    twice = "E|Pierre|Character||1.0|S1|A count.\nP|0|title|Count\nP|0|Title|Lord\n"
    ok, why = probe_checks.property_key_unique_per_entity(
        _rec(entities=saved, raw_llm_response=_raw(twice)), {}
    )
    assert not ok and "title" in why
    once = (
        "E|Pierre|Character||1.0|S1|A count.\nP|0|title|Count\n"
        "E|Andrei|Character||1.0|S1|A prince.\nP|0|title|Prince\n"
    )  # the second line is numbered wrongly, not repeated
    assert probe_checks.property_key_unique_per_entity(
        _rec(entities=saved, raw_llm_response=_raw(once)), {}
    )[0]


def test_a_repeated_relationship_is_counted_in_the_raw_reply() -> None:
    """The parser's repeat guard skips the copies, so the saved list never shows them."""
    line = "R|0|1|loves|1.0|S1|She loved him."
    pass1 = "E|Natasha|Character||1.0|S1|A girl.\nE|Andrei|Character||1.0|S1|A prince."
    saved = [{"source": 0, "target": 1, "type": "loves"}]
    rec = _rec(relationships=saved, raw_llm_response=_raw(pass1, "\n".join([line] * 9)))
    ok, why = probe_checks.no_duplicate_relationships(rec, {"max": 1})
    assert not ok and "=9 " in why
    assert probe_checks.no_duplicate_relationships(
        _rec(relationships=saved, raw_llm_response=_raw(pass1, line)), {"max": 1}
    )[0]
