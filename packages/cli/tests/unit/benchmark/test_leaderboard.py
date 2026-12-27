# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for leaderboard rendering."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from chaoscypher_cli.benchmark.leaderboard import (
    aggregate_by_model,
    render_leaderboard,
)
from chaoscypher_cli.benchmark.results import BenchmarkResult


def _row(
    *,
    model_id: str,
    model_label: str,
    dataset_id: str,
    headline_score: float,
    success: bool = True,
    error: str | None = None,
    latency_ms_per_chunk_p50: int = 1000,
    cost_usd: float = 0.0,
    dataset_version: str = "1.0",
    dataset_source: str = "builtin",
    config_name: str | None = "extraction",
    scorer_version: int = 7,
    chunks_truncated: int = 0,
    chunks_aborted_by_loop: int = 0,
) -> BenchmarkResult:
    return BenchmarkResult(
        model_id=model_id,
        model_label=model_label,
        dataset_id=dataset_id,
        dataset_kind="extraction",
        dataset_version=dataset_version,
        dataset_source=dataset_source,
        config_name=config_name,
        headline_score=headline_score,
        metrics={},
        latency_ms_total=latency_ms_per_chunk_p50 * 5,
        latency_ms_per_chunk_p50=latency_ms_per_chunk_p50,
        input_tokens=100,
        output_tokens=50,
        cost_usd=cost_usd,
        success=success,
        error=error,
        timestamp=datetime(2026, 4, 28, tzinfo=UTC),
        benchmark_version="1.0",
        scorer_version=scorer_version,
        seed=42,
        temperature=0.0,
        thinking=False,
        thinking_honoured=True,
        chunks_truncated=chunks_truncated,
        chunks_aborted_by_loop=chunks_aborted_by_loop,
    )


def test_aggregate_by_model_means_only_successful_datasets():
    rows = [
        _row(model_id="ollama/m", model_label="M", dataset_id="p1", headline_score=80),
        _row(model_id="ollama/m", model_label="M", dataset_id="p2", headline_score=60),
        _row(
            model_id="ollama/m",
            model_label="M",
            dataset_id="p3",
            headline_score=0,
            success=False,
            error="timeout",
        ),
    ]
    agg = aggregate_by_model(rows)
    assert len(agg) == 1
    assert agg[0].model_id == "ollama/m"
    assert agg[0].mean_score == 70.0  # mean of 80, 60 (p3 excluded)
    assert agg[0].failed_datasets == ["p3"]


def test_aggregate_by_model_failed_all_datasets_listed_with_none_mean():
    rows = [
        _row(
            model_id="ollama/m",
            model_label="M",
            dataset_id="p1",
            headline_score=0,
            success=False,
            error="x",
        ),
    ]
    agg = aggregate_by_model(rows)
    assert agg[0].mean_score is None
    assert agg[0].failed_datasets == ["p1"]


def test_render_leaderboard_ranks_by_quality_descending():
    rows = [
        _row(model_id="ollama/a", model_label="A", dataset_id="p1", headline_score=70),
        _row(model_id="ollama/b", model_label="B", dataset_id="p1", headline_score=80),
        _row(model_id="ollama/c", model_label="C", dataset_id="p1", headline_score=75),
    ]
    md = render_leaderboard(rows)
    # Order should be B (80), C (75), A (70).
    pos_a = md.find("| A ")
    pos_b = md.find("| B ")
    pos_c = md.find("| C ")
    assert pos_b < pos_c < pos_a


def test_render_leaderboard_includes_run_metadata_header():
    rows = [_row(model_id="ollama/m", model_label="M", dataset_id="p1", headline_score=70)]
    md = render_leaderboard(rows)
    assert "Benchmark v1.0" in md
    assert "Scorer v7" in md
    assert "1 datasets" in md or "1 dataset" in md
    assert "1 models" in md or "1 model" in md
    assert "temp=0" in md
    assert "seed=42" in md


def test_render_leaderboard_header_names_the_app_build():
    """The builds the rows were measured on are in the header; unrecorded ones are left out."""
    from dataclasses import replace

    rows = [
        replace(
            _row(model_id="ollama/a", model_label="A", dataset_id="p1", headline_score=70),
            app_version="0.5.0+gabc",
        ),
        replace(
            _row(model_id="ollama/b", model_label="B", dataset_id="p1", headline_score=60),
            app_version=None,
        ),
    ]
    assert "ChaosCypher 0.5.0+gabc . " in render_leaderboard(rows)
    assert "ChaosCypher" not in render_leaderboard([rows[1]]).splitlines()[2]


def test_render_leaderboard_warns_on_dataset_version_mismatch():
    rows = [
        _row(
            model_id="ollama/m",
            model_label="M",
            dataset_id="p1",
            headline_score=70,
            dataset_version="1.0",
        ),
        _row(
            model_id="ollama/m2",
            model_label="M2",
            dataset_id="p1",
            headline_score=70,
            dataset_version="2.0",
        ),
    ]
    md = render_leaderboard(rows)
    assert "heterogeneous" in md.lower()
    assert "p1" in md


def test_render_leaderboard_per_dataset_drilldown_present():
    rows = [
        _row(model_id="ollama/a", model_label="A", dataset_id="p1", headline_score=80),
        _row(model_id="ollama/a", model_label="A", dataset_id="p2", headline_score=60),
    ]
    md = render_leaderboard(rows)
    assert "Per-dataset scores" in md
    assert "p1" in md and "p2" in md


def test_render_leaderboard_failed_models_listed_in_did_not_complete():
    rows = [
        _row(
            model_id="ollama/broken",
            model_label="Broken",
            dataset_id="p1",
            headline_score=0,
            success=False,
            error="empty_extraction",
        ),
    ]
    md = render_leaderboard(rows)
    assert "did not complete" in md.lower()
    assert "Broken" in md


def test_render_leaderboard_user_overlay_warning():
    """When any dataset has source='user', the renderer surfaces a note."""
    rows = [
        _row(
            model_id="ollama/m",
            model_label="M",
            dataset_id="my_user_dataset",
            headline_score=70,
            dataset_source="user",
        ),
    ]
    md = render_leaderboard(rows)
    assert "user-overlay" in md.lower() or "user" in md.lower()
    assert "my_user_dataset" in md


def test_render_leaderboard_empty_input():
    md = render_leaderboard([])
    assert "No results" in md


# ---------------------------------------------------------------------------
# _result_row helper — extended constructor used by multi-kind tests
# ---------------------------------------------------------------------------


def _result_row(
    *,
    model_id: str = "ollama/test",
    model_label: str = "Test",
    dataset_id: str = "demo",
    dataset_kind: str = "extraction",
    dataset_version: str = "1.0",
    dataset_source: str = "builtin",
    config_name: str | None = "test",
    headline_score: float = 0.0,
    metrics: dict | None = None,
    cost_usd: float = 0.0,
    success: bool = True,
) -> BenchmarkResult:
    return BenchmarkResult(
        model_id=model_id,
        model_label=model_label,
        dataset_id=dataset_id,
        dataset_kind=dataset_kind,
        dataset_version=dataset_version,
        dataset_source=dataset_source,
        config_name=config_name,
        headline_score=headline_score,
        metrics=metrics or {},
        latency_ms_total=0,
        latency_ms_per_chunk_p50=0,
        input_tokens=0,
        output_tokens=0,
        cost_usd=cost_usd,
        success=success,
        error=None,
        timestamp=datetime.now(tz=UTC),
        benchmark_version="1.0",
        scorer_version=1,
        seed=42,
        temperature=0.0,
        thinking=False,
        thinking_honoured=True,
        chunks_truncated=0,
        chunks_aborted_by_loop=0,
    )


def test_render_emits_three_sections_when_all_kinds_present():
    rows = [
        _result_row(dataset_kind="extraction", model_label="Llama", headline_score=80.0),
        _result_row(
            dataset_kind="embedding",
            model_label="nomic",
            headline_score=72.0,
            metrics={
                "mrr": 0.72,
                "recall_at_1": 0.6,
                "recall_at_3": 0.85,
                "queries_unresolved": 1,
                "queries_scored": 49,
            },
        ),
        _result_row(
            dataset_kind="chat",
            model_label="GPT-4o-mini",
            headline_score=85.0,
            metrics={
                "faithfulness_avg": 4.5,
                "correctness_avg": 4.0,
                "refusal_correct_rate": 0.8,
                "judge_provider": "anthropic",
                "judge_model": "claude-opus-4-7",
            },
        ),
    ]
    md = render_leaderboard(rows)
    assert "## Extraction Leaderboard" in md
    assert "## Embedding Leaderboard" in md
    assert "## Chat Leaderboard" in md
    assert "Llama" in md and "nomic" in md and "GPT-4o-mini" in md
    assert "claude-opus-4-7" in md  # judge identity surfaced


def test_render_extraction_only_omits_other_sections():
    rows = [_result_row(dataset_kind="extraction", model_label="Llama", headline_score=80.0)]
    md = render_leaderboard(rows)
    assert "## Extraction Leaderboard" in md
    assert "## Embedding Leaderboard" not in md
    assert "## Chat Leaderboard" not in md


# ---------------------------------------------------------------------------
# Unified Overall leaderboard section (composite)
# ---------------------------------------------------------------------------


def _overall_fixture_rows() -> list[BenchmarkResult]:
    """Two extractors A/B with matching embedding+chat rows; A outscores B."""
    return [
        # Extraction rows (model_id == extractor).
        _result_row(
            model_id="ollama/a",
            model_label="Model A",
            dataset_kind="extraction",
            headline_score=90.0,
        ),
        _result_row(
            model_id="ollama/b",
            model_label="Model B",
            dataset_kind="extraction",
            headline_score=50.0,
        ),
        # Embedding rows for default embedder ollama/emb, stamped by extractor.
        _result_row(
            model_id="ollama/emb",
            model_label="Emb",
            dataset_kind="embedding",
            headline_score=85.0,
            metrics={"extractor_id": "ollama/a"},
        ),
        _result_row(
            model_id="ollama/emb",
            model_label="Emb",
            dataset_kind="embedding",
            headline_score=45.0,
            metrics={"extractor_id": "ollama/b"},
        ),
        # Chat rows for default chat ollama/c, stamped by extractor+embedder.
        _result_row(
            model_id="ollama/c",
            model_label="Chat",
            dataset_kind="chat",
            headline_score=80.0,
            metrics={"extractor_id": "ollama/a", "embedder_id": "ollama/emb"},
        ),
        _result_row(
            model_id="ollama/c",
            model_label="Chat",
            dataset_kind="chat",
            headline_score=40.0,
            metrics={"extractor_id": "ollama/b", "embedder_id": "ollama/emb"},
        ),
    ]


def test_render_overall_section_present_and_ranked():
    from chaoscypher_cli.benchmark.composite import CompositeWeights

    rows = _overall_fixture_rows()
    md = render_leaderboard(
        rows,
        default_embedder="ollama/emb",
        default_chat="ollama/c",
        weights=CompositeWeights(),
    )
    assert "## Overall Leaderboard" in md
    assert "| Rank | Model | Overall | Extraction | Retrieval | Chat | Speed | Cost |" in md
    # Higher-overall model (A) appears before B.
    assert md.index("Model A") < md.index("Model B")


def test_render_overall_section_renders_config_less():
    """`render_leaderboard(rows)` with no kwargs still emits the Overall section.

    Used by `bench show`, which has no config. Retrieval/chat fall to '-'
    because default_embedder/default_chat are None, but the section renders
    whenever extraction rows are present.
    """
    rows = [_result_row(dataset_kind="extraction", model_label="Llama", headline_score=80.0)]
    md = render_leaderboard(rows)
    assert isinstance(md, str)
    assert "## Overall Leaderboard" in md


def test_header_pins_composite_version_and_weights_default():
    rows = [_result_row(dataset_kind="extraction", model_label="Llama", headline_score=80.0)]
    md = render_leaderboard(rows)
    # Default weights baked in when no weights config is threaded through.
    assert "composite v1" in md
    assert "weights extraction=0.40" in md
    assert "retrieval=0.20" in md
    assert "chat=0.20" in md
    assert "speed=0.10" in md
    assert "cost=0.10" in md


def test_header_pins_custom_weights():
    from chaoscypher_cli.benchmark.composite import CompositeWeights

    rows = [_result_row(dataset_kind="extraction", model_label="Llama", headline_score=80.0)]
    md = render_leaderboard(
        rows,
        weights=CompositeWeights(extraction=0.5, retrieval=0.2, chat=0.2, speed=0.05, cost=0.05),
    )
    assert "composite v1" in md
    assert "weights extraction=0.50" in md
    assert "speed=0.05" in md
    assert "cost=0.05" in md


def test_render_leaderboard_warns_on_truncated_extraction() -> None:
    """A truncated run must be flagged, not silently ranked.

    Measured 2026-09-22: gemma4:31b scored 72.09 with two of six chunks cut off
    at the token budget, against 67.02 for the complete run. Truncation can
    raise a score, so a table that ranks a truncated row beside clean ones
    without saying so is actively misleading.
    """
    rows = [
        _row(
            model_id="ollama/clean",
            model_label="Clean Model",
            dataset_id="d1",
            headline_score=67.0,
        ),
        _row(
            model_id="ollama/cut",
            model_label="Cut Off Model",
            dataset_id="d1",
            headline_score=72.1,
            chunks_truncated=2,
        ),
    ]

    out = render_leaderboard(rows)

    assert "WARNING truncated extraction" in out
    assert "Cut Off Model" in out.split("WARNING truncated extraction")[1].split("\n")[0]
    # The clean model must not be named in the truncation warning.
    assert "Clean Model" not in out.split("WARNING truncated extraction")[1].split("\n")[0]


def test_render_leaderboard_no_integrity_warning_when_all_complete() -> None:
    """No warning noise when every row ran to completion."""
    rows = [
        _row(
            model_id="ollama/a",
            model_label="Model A",
            dataset_id="d1",
            headline_score=70.0,
        )
    ]

    out = render_leaderboard(rows)

    assert "WARNING truncated extraction" not in out
    assert "stopped by the output guard" not in out


def test_render_probes_section_shows_pass_rate_and_tier_columns() -> None:
    """A probes row renders its own section with per-section/tier pass rates."""
    row = _row(
        model_id="ollama/m",
        model_label="Model M",
        dataset_id="probes",
        headline_score=62.5,
    )
    row = replace(
        row,
        dataset_kind="probes",
        metrics={
            "probes_total": 8,
            "probes_passed": 5,
            "section_rates": {"E": {"easy": 100.0, "hard": 25.0}},
        },
    )

    out = render_leaderboard([row])

    assert "## Instruction Probes" in out
    assert "62.5%" in out and "5/8" in out
    assert "E easy" in out and "E hard" in out
    assert "| 100% | 25% |" in out


def test_render_marks_harness_track_rows_and_keeps_them_out_of_the_pin_line() -> None:
    """An MCP-client row is labelled unpinned and the header says which rows are."""
    metrics = {"probes_total": 2, "probes_passed": 1, "section_rates": {"A": {"easy": 50.0}}}
    local = replace(
        _row(model_id="ollama/m", model_label="Model M", dataset_id="probes", headline_score=50.0),
        dataset_kind="probes",
        metrics=metrics,
    )
    mcp = replace(
        local,
        model_id="mcp/claude-code/claude-x",
        model_label="claude-x via claude-code (MCP)",
        temperature=None,
        thinking=None,
        thinking_honoured=None,
        pins_applied=False,
        harness="mcp:claude-code",
    )

    out = render_leaderboard([local, mcp])

    assert "| claude-x via claude-code (MCP) [via MCP client, pins not applied] |" in out
    assert "| Model M |" in out
    assert "temp=0.0" in out and "thinking=off" in out  # from the pinned row only
    assert "pins not applied): claude-x via claude-code (MCP)" in out

    only_mcp = render_leaderboard([mcp])
    assert "pins not applied . " in only_mcp and "temp=" not in only_mcp


def test_harness_row_note_lists_the_client_settings_effort_and_thinking_first() -> None:
    """The client's reported settings sit in the mark: effort, thinking, then A-Z."""
    metrics = {"probes_total": 2, "probes_passed": 1, "section_rates": {"A": {"easy": 50.0}}}
    mcp = replace(
        _row(
            model_id="mcp/c/x",
            model_label="x via c (MCP)",
            dataset_id="probes",
            headline_score=50.0,
        ),
        dataset_kind="probes",
        metrics=metrics,
        temperature=None,
        thinking=None,
        pins_applied=False,
        harness="mcp:c",
        harness_settings={
            "client_version": "2.3.1",
            "thinking": "adaptive",
            "budget": 8000,
            "effort": "high",
        },
    )

    out = render_leaderboard([mcp])

    assert (
        "| x via c (MCP) [via MCP client, effort high, thinking adaptive, budget 8000, "
        "client_version 2.3.1, pins not applied] |"
    ) in out


def test_failed_probe_scored_chat_row_lands_in_the_chat_probes_section() -> None:
    """A failed judge-less chat run is listed under Grounded Chat Probes, not the judged table.

    Its metrics are empty, so classifying by ``verdicts`` put it in the judged
    Chat Leaderboard; provenance (``extras["judge_model"]``) decides now.
    """
    ok_probe = replace(
        _result_row(
            dataset_kind="chat",
            model_label="Probe OK",
            headline_score=70.0,
            metrics={"verdicts": [], "probes_total": 2, "probes_passed": 1},
        ),
        extras={"judge_model": None, "per_query": []},
    )
    failed_probe = replace(
        _result_row(dataset_kind="chat", model_label="Probe Failed", success=False),
        error="TimeoutError: slow",
        extras={"judge_model": None, "per_query": []},
    )
    judged = replace(
        _result_row(
            dataset_kind="chat",
            model_label="Judged",
            headline_score=80.0,
            metrics={"faithfulness_avg": 4.0, "judge_model": "claude-judge"},
        ),
        extras={"judge_model": "claude-judge", "per_query": []},
    )

    out = render_leaderboard([ok_probe, failed_probe, judged])

    probes_part = out.split("## Grounded Chat Probes", 1)[1]
    judged_part = out.split("## Chat Leaderboard", 1)[1].split("## Grounded Chat Probes", 1)[0]
    assert "Did not complete: Probe Failed (TimeoutError: slow)" in probes_part
    assert "Probe Failed" not in judged_part
    assert "Judged" in judged_part
    assert "Probe OK" in probes_part


def test_the_rendered_board_ends_with_exactly_one_newline():
    """Every writer saves the string as is; a text file ends with one newline."""
    from chaoscypher_cli.benchmark.leaderboard import render_leaderboard

    row = _row(model_id="ollama/a", model_label="A", dataset_id="d", headline_score=80.0)
    for rows in ([], [row]):
        md = render_leaderboard(rows)
        assert md.endswith("\n") and not md.endswith("\n\n")


def test_probe_rows_of_two_scorers_or_prompts_are_never_ranked_silently() -> None:
    """The warning names both sides; rows that share both stamps carry none."""
    from dataclasses import replace

    def probe_row(
        label: str, version: int, prompt: str | None, guard: str | None = "g1"
    ) -> BenchmarkResult:
        stamps = {"probe_prompt": prompt, "probe_guard": guard}
        base = _row(model_id=label, model_label=label, dataset_id="probes", headline_score=50.0)
        return replace(
            base,
            dataset_kind="probes",
            scorer_version=version,
            metrics={"verdicts": [{"id": "A1-easy", "section": "A", "passed": True}]},
            extras={key: value for key, value in stamps.items() if value},
        )

    new = probe_row("New", 2, "abc123")
    same = render_leaderboard([new, probe_row("Other", 2, "abc123")])
    assert "not one measurement" not in same
    assert "Probe scorer v2; prompt abc123; output guard g1; passages 1.0." in same
    rescored = render_leaderboard([new, probe_row("Old", 2, None)])
    assert "not one measurement" in rescored and "unrecorded" in rescored and "(Old)" in rescored
    for guard in ("g2", None):  # another guard, and the rows from before it was recorded
        mixed = render_leaderboard([new, probe_row("Old", 2, "abc123", guard)])
        assert "not one measurement" in mixed and "probe_guard: " in mixed
    assert "scorer_version: v1 (Old); v2 (New)" in render_leaderboard(
        [new, probe_row("Old", 1, "abc123")]
    )


def test_a_failed_stage_row_is_named_not_ranked_and_one_models_rows_say_what_they_ran_over() -> (
    None
):
    """A run that failed was ranked last with zeros, and two graphs' rows shared one label."""
    base = _row(model_id="ollama/m", model_label="M", dataset_id="d", headline_score=80.0)
    for kind, section in (("embedding", "Embedding"), ("chat", "Chat")):
        ids = {"mrr": 0.5, "faithfulness_avg": 4.0}
        rows = [
            replace(base, dataset_kind=kind, metrics={**ids, "extractor_id": "ollama/x"}),
            replace(base, dataset_kind=kind, metrics={**ids, "extractor_id": "ollama/y"}),
            replace(base, dataset_kind=kind, model_label="Solo", metrics=ids),
            replace(
                base,
                dataset_kind=kind,
                model_label="Broken",
                success=False,
                error="timed out",
                headline_score=0.0,
                metrics={},
            ),
        ]
        table = render_leaderboard(rows).split(f"## {section} Leaderboard")[1]
        assert "| M (over ollama/x) |" in table and "| M (over ollama/y) |" in table
        assert "| Solo |" in table
        assert "| Broken |" not in table
        if kind == "chat":
            assert "| Solo | 4.00 | - | - |" in table  # no score is not a score of 0
        assert "Did not complete: Broken (timed out)" in table


def test_a_grounded_probe_row_says_its_graph_also_when_it_failed() -> None:
    """The Grounded Chat Probes table and the failed runs' line name the graph like the other tables."""
    base = replace(
        _row(model_id="ollama/m", model_label="M", dataset_id="d", headline_score=80.0),
        dataset_kind="chat",
        extras={"judge_model": None},
    )
    rows = [
        replace(base, metrics={"extractor_id": "ollama/x"}),
        replace(base, metrics={"extractor_id": "ollama/y"}, success=False, error="timed out"),
    ]
    table = render_leaderboard(rows).split("## Grounded Chat Probes")[1]
    assert "| M (over ollama/x) |" in table
    assert "Did not complete: M (over ollama/y) (timed out)" in table


def test_rows_of_two_graphs_or_two_embedder_builds_are_warned_about() -> None:
    """What a row records about its graph and its index is said above the tables, once."""
    base = _row(model_id="ollama/m", model_label="M", dataset_id="d", headline_score=80.0)

    def chat(build: str | None) -> BenchmarkResult:
        return replace(
            base,
            dataset_kind="chat",
            metrics={"embedder_id": "ollama/e"},
            extras={"index_embedder_build": build},
        )

    assert "WARNING" not in render_leaderboard(
        [replace(base, extras={"served_graph": {"own": True}}), chat("a" * 64), chat(None), base]
    )
    text = render_leaderboard(
        [
            replace(base, extras={"served_graph": {"own": False}}),
            chat("sha256:" + "a" * 64),
            chat("unrecorded"),
            replace(chat("a" * 64), metrics=None, success=False),  # type: ignore[arg-type]
        ]
    )
    assert "retrieval and chat run over another" in text
    assert f"ollama/e ({'a' * 12}, unrecorded)" in text
