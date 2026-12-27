# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Probe fixtures: the Probe model, section loading and passage transforms.

A probe is a hand-written passage constructed so the correct extraction is
unambiguous, plus checks a reader can verify by reading it. Section YAML files
declare probes; :func:`load_probe_sections` validates them (every check type
must be one :class:`ProbeScorer` knows) and builds :class:`Probe` objects.

The passage transforms (:func:`splice_into_carrier`, :func:`pad_with_filler`)
turn a short probe passage into production-scale input without changing what
is extractable from it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from chaoscypher_core.benchmark.scorers.probes import ProbeScorer
from chaoscypher_core.utils.fast_yaml import load_yaml


# Entity-free filler: weather and landscape with no proper nouns, so padding a
# passage to production scale adds sentences but nothing extractable.
_FILLER_SENTENCES: tuple[str, ...] = (
    "The rain had not stopped since morning.",
    "Water ran off the roof in a steady sheet and pooled in the yard.",
    "The road beyond the gate was mud to the axles.",
    "Smoke from the wet wood hung low over the village.",
    "By afternoon the wind had turned and the clouds began to break.",
    "A thin light lay across the fields and the ditches shone.",
    "The birch trees along the lane dripped for an hour after the rain.",
    "Somewhere a dog barked and was answered from farther off.",
    "The river was high and brown and carried branches past the ford.",
    "Evening came early and the lamps were lit before supper.",
    "Frost was expected, and the shutters were closed against it.",
    "The night was still, and the only sound was the drip from the eaves.",
)


def splice_into_carrier(passage: str, carrier: str, *, seed: int = 42) -> tuple[str, int]:
    """Insert ``passage`` into ``carrier`` at a seeded sentence boundary.

    Returns the combined text and the 1-based index of the probe's first
    sentence, so targeted reference checks can be offset if needed. The probe's
    sentences stay contiguous; the insertion point is chosen from the carrier's
    sentence boundaries with a fixed seed so runs are reproducible.
    """
    import random

    from chaoscypher_core.services.sources.engine.extraction.utils.sentence_splitter import (
        split_into_sentences,
    )

    sents = split_into_sentences(carrier)
    if not sents:
        return passage, 1
    rng = random.Random(seed)  # noqa: S311 - reproducible splice position, not security
    cut = rng.randint(1, max(1, len(sents) - 1))  # never before the first sentence
    before, after = sents[:cut], sents[cut:]
    combined = " ".join(before) + "\n" + passage.strip() + "\n" + " ".join(after)
    return combined + "\n", cut + 1


def pad_with_filler(passage: str, target_chars: int) -> str:
    """Append entity-free filler sentences until ``passage`` reaches ``target_chars``."""
    out = passage.rstrip()
    i = 0
    while len(out) < target_chars:
        out += ("\n" if i == 0 else " ") + _FILLER_SENTENCES[i % len(_FILLER_SENTENCES)]
        i += 1
    return out + "\n"


PROBES_DEFAULT_PACKS: tuple[str, ...] = ("literary",)
"""The packs a probes manifest that names none is rendered with (the probe passages are literary).

A probes manifest names its packs as a dataset manifest does
(:func:`~chaoscypher_core.benchmark.packs.manifest_packs`); the CLI's probe
dataset and the MCP probe suite both read it with this default."""

_VALID_TIERS = frozenset({"easy", "medium", "hard"})


@dataclass(frozen=True)
class Probe:
    """One probe: a passage, the instruction it tests, and its checks."""

    id: str
    probe: str
    section: str
    tier: str
    instruction: str
    passage: str
    checks: tuple[dict[str, Any], ...]
    entity_exclusions: tuple[dict[str, Any], ...] = ()
    entity_types: tuple[str, ...] = ()
    strict_types: bool = False
    carrier: str | None = None
    """Relative path of a real production chunk to splice this passage into.

    A carrier tier tests the same instruction, with the same checks, inside a
    ~3,600-char extraction group taken from a real corpus through the real
    chunker - production density, not just production length. The probe's
    sentences are inserted contiguously at a seeded sentence boundary.
    """
    carrier_cast: tuple[str, ...] = ()
    """Names (with aliases, ``name|alias|alias``) the carrier is known to
    contain, for the ``carrier_coverage`` and ``no_invention`` checks."""


def load_probe_sections(pack_dir: Path, section_files: list[str]) -> list[Probe]:
    """Load every probe from the listed section files under ``pack_dir``."""
    probes: list[Probe] = []
    seen: set[str] = set()
    for name in section_files:
        path = pack_dir / name
        data = load_yaml(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "probes" not in data:
            msg = f"{path}: section file must be a mapping with a 'probes' list"
            raise ValueError(msg)
        section = str(data.get("section", Path(name).stem))
        for raw in data["probes"]:
            probe = _parse_probe(raw, section=section, pack_dir=pack_dir, path=path)
            if probe.id in seen:
                msg = f"{path}: duplicate probe id {probe.id!r}"
                raise ValueError(msg)
            seen.add(probe.id)
            probes.append(probe)
    return probes


def _parse_probe(raw: dict[str, Any], *, section: str, pack_dir: Path, path: Path) -> Probe:
    """Validate one raw probe mapping from a section file and build a Probe."""
    for key in ("id", "probe", "tier", "instruction", "checks"):
        if key not in raw:
            msg = f"{path}: probe missing required field {key!r}"
            raise ValueError(msg)
    tier = str(raw["tier"])
    if tier not in _VALID_TIERS:
        msg = f"{path}: probe {raw['id']!r} has unknown tier {tier!r}"
        raise ValueError(msg)
    if "passage_ref" in raw:
        passage = (pack_dir / str(raw["passage_ref"])).read_text(encoding="utf-8")
    elif "passage" in raw:
        passage = str(raw["passage"])
    else:
        msg = f"{path}: probe {raw['id']!r} needs 'passage' or 'passage_ref'"
        raise ValueError(msg)
    checks = raw["checks"]
    if not isinstance(checks, list) or not checks:
        msg = f"{path}: probe {raw['id']!r} needs a non-empty 'checks' list"
        raise ValueError(msg)
    for c in checks:
        if not isinstance(c, dict) or "type" not in c:
            msg = f"{path}: probe {raw['id']!r} has a check without a 'type'"
            raise ValueError(msg)
        if c["type"] not in ProbeScorer.CHECKS:
            msg = f"{path}: probe {raw['id']!r} uses unknown check type {c['type']!r}"
            raise ValueError(msg)
    return Probe(
        id=str(raw["id"]),
        probe=str(raw["probe"]),
        section=section,
        tier=tier,
        instruction=str(raw["instruction"]),
        passage=passage,
        checks=tuple(dict(c) for c in checks),
        entity_exclusions=tuple(dict(e) for e in (raw.get("entity_exclusions") or [])),
        entity_types=tuple(str(t) for t in (raw.get("entity_types") or [])),
        strict_types=bool(raw.get("strict_types", False)),
        carrier=str(raw["carrier"]) if raw.get("carrier") else None,
        carrier_cast=tuple(str(c) for c in (raw.get("carrier_cast") or [])),
    )


def prepare_probe_passage(
    probe: Probe, pack_dir: Path, *, seed: int = 42, pad_to_chars: int = 0
) -> tuple[str, int]:
    """Return the text a probe sends to the extractor and its first sentence index.

    A carrier probe is spliced into its carrier chunk (resolved against
    ``pack_dir``) at a ``seed``-chosen sentence boundary; with ``pad_to_chars``
    > 0 entity-free filler is appended until the text reaches that length.
    ``probe_offset`` is the 1-based index of the probe's first sentence (1
    when nothing precedes it). The local runner and the MCP benchmark both
    call this, so the two send byte-identical passages.
    """
    passage = probe.passage
    probe_offset = 1
    if probe.carrier:
        carrier_text = (pack_dir / probe.carrier).read_text(encoding="utf-8")
        passage, probe_offset = splice_into_carrier(passage, carrier_text, seed=seed)
    if pad_to_chars > 0:
        passage = pad_with_filler(passage, pad_to_chars)
    return passage, probe_offset


def probe_node_templates(probe: Probe, default_node_templates: str) -> str:
    """Return the node templates a probe's entity prompt lists.

    A probe that declares ``entity_types`` replaces the domain's node
    templates with exactly those types (one ``- Type`` line each); otherwise
    the domain's formatted templates are used unchanged.
    """
    if probe.entity_types:
        return "\n".join(f"- {t}" for t in probe.entity_types)
    return default_node_templates


PROBE_PARSE_KWARGS: tuple[str, ...] = (
    "entity_exclusions",
    "valid_entity_type_names",
    "named_referent_types",
    "normalization_rules",
    "property_type_mapping",
)
"""The ``extract_single_chunk`` keywords the entity checks read beside the harvest limits:
what ``parse_entity_harvest`` and ``parse_harvest_outputs`` take (:func:`probe_parse_kwargs`)."""


def probe_stack_inputs(stack: Any, engine_settings: Any) -> dict[str, Any]:
    """Every ``extract_single_chunk`` input the probes take from their pack stack: the plan's.

    The extraction plan a stored source on ``stack`` runs with
    (``build_extraction_plan`` with the stored row's preset, as the queue
    and the extraction recipe plan it), whole: everything that shapes the two
    prompts (the type lists, the guidance, the examples, the exclusions and
    the strict-type line) and everything the per-chunk checks read (the
    vocabularies, the floor's keyword tier, the named-referent types, the
    property mapping, the limits and the filtering mode). Nothing is picked
    here, so an input the plan gains reaches the probes without an edit.
    Until 2026-12-21 the checks read the core types alone (every
    ``Person/character`` came back flagged ``unplaced_type``); until
    2026-12-23 the prompt lacked the stack's guidance, exclusions and strict
    line, so the probes tested the core instructions, not the product's
    prompt. The local runner (``ProbeDataset``), the MCP probe suite and the
    rescore script's reparse all read this.

    Args:
        stack: The probes' ``DomainStack`` (the floor and the manifest's packs).
        engine_settings: ``EngineSettings``.
    """
    from chaoscypher_core.services.sources.engine.extraction.extraction_plan import (
        build_extraction_plan,
        stored_source_row,
    )

    plan = build_extraction_plan(stack, engine_settings, source_row=stored_source_row())
    return dict(plan.chunk_kwargs)


def probe_chunk_kwargs(probe: Probe, stack_inputs: dict[str, Any]) -> dict[str, Any]:
    """The ``extract_single_chunk`` keywords for one probe (all but ``chunk_content``).

    The plan's inputs (:func:`probe_stack_inputs`) unchanged for a probe that
    declares nothing of its own: its prompt is byte for byte the product's
    for that text. What a probe declares is laid over them the way a pack
    adds to a stack: its exclusions join the stack's (which every product
    prompt carries; replacing them would send a prompt no source ever gets),
    and it can switch strict types on, never off. Only a type list replaces
    the stack's (:func:`probe_node_templates`): "no type outside this list"
    needs the list to be the probe's.
    """
    from chaoscypher_core.services.sources.engine.extraction.domains.config_schema import (
        ExclusionRule,
    )

    return {
        **stack_inputs,
        "node_templates_formatted": probe_node_templates(
            probe, stack_inputs["node_templates_formatted"]
        ),
        "entity_exclusions": [
            *(stack_inputs["entity_exclusions"] or []),
            *(ExclusionRule(**e) for e in probe.entity_exclusions),
        ]
        or None,
        "strict_entity_types": probe.strict_types or stack_inputs["strict_entity_types"],
        "valid_entity_type_names": (
            set(probe.entity_types) or stack_inputs["valid_entity_type_names"]
        ),
    }


def probe_harvest_limits(extractor: Any, chunk_kwargs: dict[str, Any]) -> Any:
    """The harvest limits a probe's answers are parsed under, without an LLM call.

    Resolved from the same keywords ``extract_single_chunk`` resolves them
    from (the plan's limits, filtering mode, evidence mode and
    vocabularies). Read by the MCP probe suite and the rescore script's
    reparse.
    """
    return extractor.resolve_harvest_limits(
        domain_extraction_limits=chunk_kwargs["domain_extraction_limits"],
        filtering_mode=chunk_kwargs["filtering_mode"],
        evidence_validation_mode=chunk_kwargs["evidence_validation_mode"],
        type_vocabulary=chunk_kwargs["type_vocabulary"],
        relation_vocabulary=chunk_kwargs["relation_vocabulary"],
        name_conventions=chunk_kwargs["name_conventions"],
    )


def probe_parse_kwargs(chunk_kwargs: dict[str, Any]) -> dict[str, Any]:
    """The entity-check keywords of a probe's :func:`probe_chunk_kwargs` (:data:`PROBE_PARSE_KWARGS`)."""
    return {name: chunk_kwargs[name] for name in PROBE_PARSE_KWARGS}


_PROMPT_SAMPLE = Probe(
    id="prompt-sample",
    probe="prompt-sample",
    section="A",
    tier="easy",
    instruction="",
    passage="",
    checks=(),
    entity_exclusions=({"description": "A sample exclusion", "examples": ["Sample Name"]},),
    entity_types=("SampleType",),
    strict_types=True,
)
"""A probe that declares all it can: what :func:`probe_prompt_recipe` renders beside a plain one."""


def probe_prompt_recipe(extractor: Any, stack_inputs: dict[str, Any]) -> str:
    """A hash of the prompts the probes send, stamped on every probe row (:data:`PROBE_PROMPT_KEY`).

    The system prompt and both passes' templates (the text and the pass-1
    entities as placeholders) for a probe that declares nothing and for one
    that declares its own types and exclusions, rendered as extraction
    renders them. Two rows with different recipes answered different
    prompts: no rescore makes them one measurement
    (``results.probe_comparability_findings``). Computed, not bumped by
    hand, so a changed template, guidance, pack or setting moves it.
    """
    plain = replace(_PROMPT_SAMPLE, entity_exclusions=(), entity_types=(), strict_types=False)
    parts: list[str] = []
    for probe in (plain, _PROMPT_SAMPLE):
        # the empty text renders the system prompt; the templates carry the rest
        kw = probe_chunk_kwargs(probe, stack_inputs)
        parts.append(extractor.render_chunk_prompts(kw, "", []).system_prompt)
        parts.extend(extractor.render_plan_templates(kw, known_entities=""))
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:12]


def probe_guard_recipe(extractor: Any, stack_inputs: dict[str, Any]) -> str:
    """The output guard a probe's answers are made under (:data:`~chaoscypher_core.benchmark.results.PROBE_GUARD_KEY`).

    The limits the product resolves for the probes' packs, and what the guard
    does to fixed samples under them. Two rows with different recipes were cut
    by different rules: no rescore makes them one measurement.
    """
    from chaoscypher_core.benchmark.extraction_recipe import output_guard_recipe

    limits = probe_harvest_limits(extractor, stack_inputs)
    return output_guard_recipe(extractor.settings, limits.max_entity_count)


def completion_counters(records: list[dict[str, Any]]) -> tuple[int, int]:
    """Count probe runs cut off by the token limit and by the output guard.

    Probe rows must carry the same integrity counters as corpus rows so the
    leaderboard's truncation warning fires for them: measured 2026-09-24, GLM
    4.7 Flash hit the limit or the output guard on 19/21 carrier probes and
    rendered as a clean row because the counters stayed at zero.
    """
    truncated = sum(1 for r in records if r.get("finish_reason") == "length")
    aborted = sum(1 for r in records if r.get("aborted_by_loop"))
    return truncated, aborted


__all__ = [
    "PROBE_PARSE_KWARGS",
    "Probe",
    "completion_counters",
    "load_probe_sections",
    "pad_with_filler",
    "prepare_probe_passage",
    "probe_chunk_kwargs",
    "probe_guard_recipe",
    "probe_harvest_limits",
    "probe_node_templates",
    "probe_parse_kwargs",
    "probe_prompt_recipe",
    "probe_stack_inputs",
    "splice_into_carrier",
]
