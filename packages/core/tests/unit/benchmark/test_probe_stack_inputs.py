# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The probes send the product's prompt: the extraction plan's inputs, whole.

2026-12-21: a first fix passed the three vocabularies but not
``normalization_rules`` (the floor's keyword tier), ``named_referent_types``,
``property_type_mapping``, the limits or the filtering mode. 2026-12-23
(owner decision): the prompt also lacked both guidance texts, the stack's
exclusions and its strict-type line. The probes now take the plan's chunk
kwargs whole, so an input the plan gains reaches them without an edit here.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from chaoscypher_core.benchmark import probes as probes_module
from chaoscypher_core.benchmark.probes import (
    PROBE_PARSE_KWARGS,
    Probe,
    load_probe_sections,
    prepare_probe_passage,
    probe_chunk_kwargs,
    probe_guard_recipe,
    probe_prompt_recipe,
    probe_stack_inputs,
)
from chaoscypher_core.services.sources.engine.extraction.domains.registry import DomainRegistry
from chaoscypher_core.services.sources.engine.extraction.domains.stack import DomainStack
from chaoscypher_core.services.sources.engine.extraction.extraction_plan import (
    CHUNK_KWARG_NAMES,
    build_extraction_plan,
    stored_source_row,
)
from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
    AIEntityExtractor,
)
from chaoscypher_core.settings import EngineSettings


PASSAGE = "Kutuzov commanded the Russian army in 1812. Bagration served under him."
ENTITIES = [{"name": "Kutuzov", "type": "Character"}, {"name": "Bagration", "type": "Character"}]


def _stack() -> DomainStack:
    return DomainStack.resolve(DomainRegistry(), ("literary",))


def _plan() -> dict[str, Any]:
    return dict(
        build_extraction_plan(
            _stack(), EngineSettings(), source_row=stored_source_row()
        ).chunk_kwargs
    )


def _probe(**over: Any) -> Probe:
    plain = Probe(
        id="X-easy", probe="X", section="A", tier="easy", instruction="i", passage="p.", checks=()
    )
    return replace(plain, **over)


def _kwargs(**over: Any) -> dict[str, Any]:
    return probe_chunk_kwargs(_probe(**over), probe_stack_inputs(_stack(), EngineSettings()))


def test_a_plain_probe_gets_the_plan_unchanged() -> None:
    kw, plan = _kwargs(), _plan()
    assert set(kw) == CHUNK_KWARG_NAMES
    assert {k for k in plan if kw[k] != plan[k]} == set()


def test_a_plain_probe_s_prompts_are_the_product_s_byte_for_byte() -> None:
    """Both passes, guidance, exclusions and strict line included."""
    plan = _plan()
    extractor = AIEntityExtractor(settings=EngineSettings())
    sent = extractor.render_chunk_prompts(_kwargs(), PASSAGE, ENTITIES)
    assert sent == extractor.render_chunk_prompts(plan, PASSAGE, ENTITIES)
    assert plan["entity_guidance"] and plan["entity_guidance"] in sent.entity_prompt
    assert plan["relationship_guidance"]
    assert plan["relationship_guidance"] in sent.relationship_prompt
    for rule in plan["entity_exclusions"]:
        assert rule.description in sent.entity_prompt


def test_a_probe_s_exclusions_join_the_stack_s() -> None:
    """Replacing them would send a prompt without rules every import sends."""
    own = {"description": "The commander", "examples": ["Kutuzov"]}
    rules = _kwargs(entity_exclusions=(own,))["entity_exclusions"]
    assert rules[:-1] == _plan()["entity_exclusions"]
    assert rules[-1].description == "The commander"


def test_a_probe_can_switch_strict_types_on_and_never_off() -> None:
    assert _plan()["strict_entity_types"] is True  # what the literary pack sends
    assert _kwargs(strict_types=False)["strict_entity_types"] is True
    loose = probe_stack_inputs(_stack(), EngineSettings()) | {"strict_entity_types": False}
    assert probe_chunk_kwargs(_probe(strict_types=True), loose)["strict_entity_types"] is True


@pytest.mark.parametrize(
    "changed",
    [
        "entity_guidance",
        "relationship_guidance",
        "entity_examples",
        "relationship_examples",
        "edge_templates_formatted",
        "node_templates_formatted",
    ],
)
def test_the_prompt_recipe_moves_with_every_prompt_input(changed: str) -> None:
    extractor = AIEntityExtractor(settings=EngineSettings())
    inputs = probe_stack_inputs(_stack(), EngineSettings())
    recipe = probe_prompt_recipe(extractor, inputs)
    assert recipe == probe_prompt_recipe(extractor, inputs)
    assert recipe != probe_prompt_recipe(extractor, inputs | {changed: "Something else."})


def test_the_prompt_recipe_reads_exclusions_and_the_system_prompt() -> None:
    extractor = AIEntityExtractor(settings=EngineSettings())
    inputs = probe_stack_inputs(_stack(), EngineSettings())
    recipe = probe_prompt_recipe(extractor, inputs)
    assert recipe != probe_prompt_recipe(extractor, inputs | {"entity_exclusions": None})
    assert recipe != probe_prompt_recipe(extractor, inputs | {"strict_entity_types": False})
    extractor._system_prompt = "Another system prompt."
    assert recipe != probe_prompt_recipe(extractor, inputs)


def test_the_parse_inputs_are_what_the_harvest_parsers_take() -> None:
    """The MCP suite and the reparse pass PROBE_PARSE_KWARGS to both parsers."""
    for method in (AIEntityExtractor.parse_entity_harvest, AIEntityExtractor.parse_harvest_outputs):
        assert set(PROBE_PARSE_KWARGS) <= set(inspect.signature(method).parameters), method


FIXTURE_DIGESTS = {"0.1": "bfd47a5461a2"}  # pragma: allowlist secret - a content digest
"""What the probes send, per fixture version. A new digest is a new version, never an edit of one."""


def test_the_fixture_version_names_what_the_probes_send() -> None:
    """Rows compare on the version, so a passage must not move under it.

    Hashed as sent (a carrier's splice included): the second chunk's splice
    moved after October 2026 under the same version.
    """
    from chaoscypher_core.mcp.benchmark import PROBE_SEED

    pack = Path(probes_module.__file__).parent / "data" / "probes"
    manifest = yaml.safe_load((pack / "manifest.yaml").read_text(encoding="utf-8"))
    sent = [
        (
            p.id,
            prepare_probe_passage(p, pack, seed=PROBE_SEED, pad_to_chars=0)[0],
            p.entity_exclusions,
            p.entity_types,
            p.strict_types,
        )
        for p in load_probe_sections(pack, manifest["sections"])
    ]
    digest = hashlib.sha256(json.dumps(sent, sort_keys=True).encode()).hexdigest()[:12]
    assert digest == FIXTURE_DIGESTS.get(manifest["version"]), (
        "what the probes send changed: bump `version` in data/probes/manifest.yaml and add its "
        f"digest ({digest}) here"
    )


def test_the_guard_recipe_reads_the_limit_the_packs_resolve_to() -> None:
    """The entity limit in force is the plan's (a pack may set it), not the setting's."""
    extractor = AIEntityExtractor(settings=EngineSettings())
    inputs = probe_stack_inputs(_stack(), EngineSettings())
    recipe = probe_guard_recipe(extractor, inputs)
    assert recipe == probe_guard_recipe(extractor, inputs)
    assert recipe == probe_guard_recipe(extractor, inputs | {"entity_guidance": "Else."})
    limits = dict(inputs.get("domain_extraction_limits") or {}) | {"loop_max_entity_count": 30}
    assert recipe != probe_guard_recipe(extractor, inputs | {"domain_extraction_limits": limits})
