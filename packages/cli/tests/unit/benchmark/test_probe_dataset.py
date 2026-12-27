# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""ProbeDataset runner tests: probe selection and what reaches the extractor.

The checker unit tests live with the scorer in Core
(``packages/core/tests/unit/benchmark/test_probe_scorer.py``).
"""

from __future__ import annotations

import pytest

from chaoscypher_cli.benchmark.probe_dataset import Probe


_TEMPLATES = {
    "node_templates": "",
    "edge_templates": "",
    "entity_examples": "",
    "relationship_examples": "",
}
"""What ``format_extraction_templates`` returns, empty."""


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


def _stub_run_context(monkeypatch, ds):
    """Neutralise everything ``ProbeDataset.run`` needs except the filter.

    ``run`` defers its imports, so each one is patched at its source module.
    Returns the list ``_run_probe`` appends the probe ids it is handed to.
    """
    from types import SimpleNamespace

    from chaoscypher_cli.benchmark import extraction_dataset as ed_mod
    from chaoscypher_core.services.sources.engine.extraction import orchestration as orch_mod
    from chaoscypher_core.services.sources.engine.extraction.domains import factory as factory_mod
    from chaoscypher_core.services.sources.engine.extraction.domains.registry import (
        DomainRegistry,
    )
    from chaoscypher_core.settings import EngineSettings

    ctx = SimpleNamespace(settings=EngineSettings(), database_name="db")

    monkeypatch.setattr(
        ed_mod.ExtractionDataset, "_build_temp_context", lambda self, model: ctx, raising=True
    )
    # The shipped floor and packs: the probe's stack is resolved from them.
    monkeypatch.setattr(factory_mod, "get_domain_registry", lambda s, d: DomainRegistry())
    monkeypatch.setattr(orch_mod, "format_extraction_templates", lambda *a, **kw: _TEMPLATES)
    # `_run_probe` is stubbed below, so the extractor only renders the prompt stamp.
    monkeypatch.setattr(ds, "_teardown", lambda ctx: None)

    ran: list[str] = []

    async def fake_run_probe(probe, extractor, templates, model):
        ran.append(probe.id)
        return {"latency_ms": 1, "input_tokens": 0, "output_tokens": 0}

    monkeypatch.setattr(ds, "_run_probe", fake_run_probe)
    return ran


def _probe_dataset(only):
    from chaoscypher_cli.benchmark.probe_dataset import ProbeDataset

    return ProbeDataset(
        id="p",
        version="1",
        packs=("literary",),
        probes=[
            _probe("A-easy", "easy", [{"type": "finish_stop"}]),
            _probe("B-easy", "easy", [{"type": "finish_stop"}]),
        ],
        only=only,
    )


@pytest.mark.asyncio
async def test_only_filter_restricts_probe_selection(monkeypatch) -> None:
    """`only` was shipped without a test (review note on #655).

    Drives ``run()`` so the production filter at probe_dataset.py:144 is the
    code under test. The previous version of this test evaluated a copy of
    that comprehension in its own body, so replacing the production line with
    ``list(self.probes)`` left it green.
    """
    from types import SimpleNamespace

    ds = _probe_dataset(frozenset({"B-easy"}))
    ran = _stub_run_context(monkeypatch, ds)
    model = SimpleNamespace(provider="openai", model="m", model_id="openai/m", label="m")

    out = await ds.run(model)

    assert out.error is None, out.error
    assert ran == ["B-easy"], "only the selected probe may reach the extractor"
    assert out.extras["selected_ids"] == ["B-easy"]


@pytest.mark.asyncio
async def test_only_unset_runs_every_probe(monkeypatch) -> None:
    """The ``only is None`` arm of the same filter, and its selected_ids stamp."""
    from types import SimpleNamespace

    ds = _probe_dataset(None)
    ran = _stub_run_context(monkeypatch, ds)
    model = SimpleNamespace(provider="openai", model="m", model_id="openai/m", label="m")

    out = await ds.run(model)

    assert out.error is None, out.error
    assert ran == ["A-easy", "B-easy"]
    assert out.extras["selected_ids"] == ["A-easy", "B-easy"]


@pytest.mark.asyncio
async def test_the_probe_templates_are_rendered_from_the_floor_and_every_pack(monkeypatch) -> None:
    """``packs`` builds the stack with ``DomainStack.resolve``: the floor and each pack, sorted."""
    from types import SimpleNamespace

    from chaoscypher_core.services.sources.engine.extraction import orchestration as orch_mod

    ds = _probe_dataset(None)
    ds.packs = ("historical", "literary")
    _stub_run_context(monkeypatch, ds)
    stacks = []

    def record(stack, **kw):
        stacks.append(stack)
        return _TEMPLATES

    monkeypatch.setattr(orch_mod, "format_extraction_templates", record)
    model = SimpleNamespace(provider="openai", model="m", model_id="openai/m", label="m")
    out = await ds.run(model)
    assert out.error is None, out.error
    (stack,) = stacks
    assert stack.names == ("historical", "literary")
    assert stack.floor.name == "generic"


@pytest.mark.asyncio
async def test_run_probe_sends_the_transformed_passage_to_the_extractor(tmp_path) -> None:
    """Regression: the extractor must receive the padded/spliced text.

    2026-09-24: _run_probe computed the transformed passage and then passed
    probe.passage anyway, so pad_to_chars and carrier were silent no-ops - the
    "padded" run sent byte-identical input to the native run.
    """
    from types import SimpleNamespace

    from chaoscypher_cli.benchmark.probe_dataset import ProbeDataset

    seen: dict = {}

    async def fake_extract(**kw):
        seen["chunk_content"] = kw["chunk_content"]
        return [], [], 10, 5, {"finish_reason": "stop", "sentences": [], "_prompt_data": {}}

    (tmp_path / "carrier.txt").write_text(
        "Anna received her guests. Vasili arrived late. The abbe spoke."
    )
    probe = Probe(
        id="X-easy-carrier",
        probe="X",
        section="H",
        tier="hard",
        instruction="i",
        passage="Kutuzov slept.",
        checks=({"type": "finish_stop"},),
        carrier="carrier.txt",
    )
    ds = ProbeDataset(
        id="p",
        version="1",
        packs=("literary",),
        probes=[probe],
        pack_dir=tmp_path,
        pad_to_chars=800,
    )
    model = SimpleNamespace(provider="ollama", model="m", model_id="ollama/m", label="m")
    rec = await ds._run_probe(
        probe,
        SimpleNamespace(extract_single_chunk=fake_extract),
        {
            "node_templates_formatted": "",
            "edge_templates_formatted": "",
            "entity_examples": None,
            "relationship_examples": None,
            "type_vocabulary": None,
            "relation_vocabulary": None,
            "name_conventions": None,
            "valid_entity_type_names": None,
            "entity_exclusions": None,
            "strict_entity_types": True,
        },
        model,
    )
    sent = seen["chunk_content"]
    assert "Kutuzov slept." in sent and "Vasili arrived late." in sent  # spliced
    assert len(sent) >= 800  # padded
    assert rec["probe_offset"] >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("written", "placed"),
    [("Person/character", "Person"), ("Firm", "Organization")],
    ids=["offered-subtype", "floor-keyword-tier"],
)
async def test_the_probe_checks_read_the_plan_of_the_prompt_stack(
    monkeypatch, written, placed
) -> None:
    """The real probe call: what the plan's checks place, the probe places, unflagged.

    Regression (2026-12-20 Glimmer 1.5 run): ``_run_probe`` rendered the
    prompt from the literary pack (``Person/character``) but called
    ``extract_single_chunk`` without the stack's ``type_vocabulary``,
    ``relation_vocabulary`` or ``name_conventions``, so the type rescue read
    the core types alone and flagged 3,960 of 5,932 probe entities
    ``unplaced_type``; and without its ``normalization_rules`` (the floor's
    keyword tier), so a ``Firm`` stayed an unplaced Concept. Drives ``run``
    -> ``_run_probe`` -> ``extract_single_chunk`` with only the model's
    answer scripted.
    """
    from types import SimpleNamespace

    from chaoscypher_cli.benchmark import extraction_dataset as ed_mod
    from chaoscypher_cli.benchmark.probe_dataset import ProbeDataset
    from chaoscypher_core.benchmark.probes import probe_guard_recipe, probe_prompt_recipe
    from chaoscypher_core.benchmark.results import PROBE_GUARD_KEY, PROBE_PROMPT_KEY
    from chaoscypher_core.services.sources.engine.deduplication.name_identity import (
        UNPLACED_TYPE_KEY,
        WRITTEN_TYPE_KEY,
    )
    from chaoscypher_core.services.sources.engine.extraction.domains import factory as factory_mod
    from chaoscypher_core.services.sources.engine.extraction.domains.registry import (
        DomainRegistry,
    )
    from chaoscypher_core.services.sources.engine.extraction.domains.stack import DomainStack
    from chaoscypher_core.services.sources.engine.extraction.extraction_plan import (
        build_extraction_plan,
        stored_source_row,
    )
    from chaoscypher_core.services.sources.engine.extraction.utils import ai_entities as ai_mod
    from chaoscypher_core.settings import EngineSettings
    from chaoscypher_core.testing.extraction_llm import ScriptedExtractionLLM

    llm = ScriptedExtractionLLM(
        pass1_answers=[
            # Descriptions without a rescue keyword: the written type decides.
            f"E|Kutuzov|{written}||1.0|S1|Kutuzov is named in the first sentence.\n"
            f"E|Bagration|{written}||1.0|S2|Bagration is named in the second sentence.\n"
        ],
        pass2_answers=["R|1|0|serves_under|1.0|S2|Bagration led the Second Army under Kutuzov.\n"],
    )
    real_extractor = ai_mod.AIEntityExtractor

    def scripted_extractor(settings):
        extractor = real_extractor(settings=settings)
        extractor.call_llm = llm
        return extractor

    ctx = SimpleNamespace(settings=EngineSettings(), database_name="db")
    monkeypatch.setattr(
        ed_mod.ExtractionDataset, "_build_temp_context", lambda self, model: ctx, raising=True
    )
    monkeypatch.setattr(factory_mod, "get_domain_registry", lambda s, d: DomainRegistry())
    monkeypatch.setattr(ai_mod, "AIEntityExtractor", scripted_extractor)
    probe = Probe(
        id="S1-easy",
        probe="S1",
        section="A",
        tier="easy",
        instruction="i",
        passage="Kutuzov commanded the Russian army in 1812. "
        "Bagration led the Second Army under Kutuzov.",
        checks=({"type": "finish_stop"},),
    )
    ds = ProbeDataset(id="p", version="1", packs=("literary",), probes=[probe])
    monkeypatch.setattr(ds, "_teardown", lambda ctx: None)
    model = SimpleNamespace(provider="openai", model="m", model_id="openai/m", label="m")

    out = await ds.run(model)

    assert out.error is None, out.error
    assert "Person/character" in llm.prompts[0]  # the prompt teaches the subtype
    # Both prompts are the ones an import of this text sends, and the row says which.
    settings = ctx.settings
    plan = build_extraction_plan(
        DomainStack.resolve(DomainRegistry(), ("literary",)),
        settings,
        source_row=stored_source_row(),
    ).chunk_kwargs
    extractor = real_extractor(settings=settings)
    listed = out.extras["probes"][0]["entities"]
    product = extractor.render_chunk_prompts(plan, probe.passage, listed)
    assert llm.prompts == [product.entity_prompt, product.relationship_prompt]
    assert out.extras[PROBE_PROMPT_KEY] == probe_prompt_recipe(extractor, plan)
    assert out.extras[PROBE_GUARD_KEY] == probe_guard_recipe(extractor, plan)
    assert "num_ctx" in out.extras  # None for a cloud model: only Ollama has one to set
    (rec,) = out.extras["probes"]
    assert "error" not in rec, rec
    assert len(rec["entities"]) == 2
    for entity in rec["entities"]:
        props = entity.get("properties") or {}
        assert UNPLACED_TYPE_KEY not in props and WRITTEN_TYPE_KEY not in props, entity
        assert entity["type"] == placed
