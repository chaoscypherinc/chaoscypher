# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Leaderboard aggregation and Markdown rendering."""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from chaoscypher_cli.benchmark.composite import (
    COMPOSITE_VERSION,
    CompositeWeights,
    compute_extractor_composites,
)
from chaoscypher_cli.benchmark.embedder_build import INDEX_BUILD
from chaoscypher_cli.benchmark.results import format_harness_settings
from chaoscypher_core.benchmark.results import (
    is_probe_row,
    probe_comparability,
    probe_comparability_findings,
)


if TYPE_CHECKING:
    from chaoscypher_cli.benchmark.results import BenchmarkResult


@dataclass(frozen=True)
class ModelAggregate:
    """Aggregated stats for one model across the datasets it ran on.

    Attributes:
        model_id: ``provider/model`` identifier.
        model_label: Human-readable name.
        mean_score: Mean of headline_score across succeeded datasets, or
            None when every dataset failed.
        median_latency_ms_per_chunk_p50: Median of per-dataset p50
            latencies across succeeded datasets.
        total_cost_usd: Sum of cost across all datasets (succeeded + failed).
        succeeded_datasets: Dataset ids the model ran successfully on.
        failed_datasets: Dataset ids the model failed on.
    """

    model_id: str
    model_label: str
    mean_score: float | None
    median_latency_ms_per_chunk_p50: int
    total_cost_usd: float
    succeeded_datasets: list[str] = field(default_factory=list)
    failed_datasets: list[str] = field(default_factory=list)


def aggregate_by_model(rows: list[BenchmarkResult]) -> list[ModelAggregate]:
    """Group rows by model and compute mean/median/totals."""
    by_model: dict[str, list[BenchmarkResult]] = {}
    for r in rows:
        by_model.setdefault(r.model_id, []).append(r)

    out: list[ModelAggregate] = []
    for model_id, model_rows in by_model.items():
        succeeded = [r for r in model_rows if r.success]
        failed = [r for r in model_rows if not r.success]
        mean = statistics.mean(r.headline_score for r in succeeded) if succeeded else None
        med_lat = (
            int(statistics.median(r.latency_ms_per_chunk_p50 for r in succeeded))
            if succeeded
            else 0
        )
        total_cost = sum(r.cost_usd for r in model_rows)
        out.append(
            ModelAggregate(
                model_id=model_id,
                model_label=model_rows[0].model_label,
                mean_score=mean,
                median_latency_ms_per_chunk_p50=med_lat,
                total_cost_usd=total_cost,
                succeeded_datasets=[r.dataset_id for r in succeeded],
                failed_datasets=[r.dataset_id for r in failed],
            )
        )
    return out


def render_leaderboard(
    rows: list[BenchmarkResult],
    *,
    default_embedder: str | None = None,
    default_chat: str | None = None,
    weights: CompositeWeights | None = None,
) -> str:
    """Render rows as a Markdown leaderboard.

    Groups result rows by ``dataset_kind`` and emits one section per kind
    that is present (extraction, embedding, chat).  A shared run-metadata
    preamble appears at the top, and a unified **Overall** section (one row
    per extractor LLM, with a sortable composite) leads the body whenever
    extraction rows are present.

    Layout: header with run metadata (and config name when present); the
    Overall leaderboard; per-kind sections (extraction → embedding → chat);
    each extraction section contains a ranked headline table, per-dataset
    drill-down, and "did not complete" subsection.

    Args:
        rows: Result rows across all stages.
        default_embedder: ``<provider>/<model>`` held fixed when attributing
            retrieval to an extractor; None drops the retrieval dimension.
        default_chat: ``<provider>/<model>`` held fixed when attributing chat
            to an extractor; None drops the chat dimension.
        weights: Composite Overall weights; None uses :class:`CompositeWeights`
            defaults.
    """
    if not rows:
        return "# ChaosCypher Extraction Benchmark\n\nNo results.\n"

    preamble_lines = _build_header_section(rows, weights=weights)
    preamble = "\n".join(preamble_lines)

    by_kind: dict[str, list[BenchmarkResult]] = {}
    for r in rows:
        by_kind.setdefault(r.dataset_kind, []).append(r)

    sections: list[str] = []
    if "extraction" in by_kind:
        sections.append(
            _render_overall_section(
                rows,
                default_embedder=default_embedder,
                default_chat=default_chat,
                weights=weights,
            )
        )
        sections.append(_render_extraction_section(by_kind["extraction"]))
    if "embedding" in by_kind:
        sections.append(_render_embedding_section(by_kind["embedding"]))
    if "chat" in by_kind:
        judged = [r for r in by_kind["chat"] if not _is_probe_scored_chat(r)]
        if judged:
            sections.append(_render_chat_section(judged))
    if "probes" in by_kind:
        sections.append(_render_probes_section(by_kind["probes"]))
    # Chat rows scored by the pass/fail chat probes share the probe renderer;
    # judged chat rows keep their own section.
    chat_rows = by_kind.get("chat", [])
    probe_chat = [r for r in chat_rows if _is_probe_scored_chat(r)]
    if probe_chat:
        sections.append(
            _render_probes_section(
                probe_chat,
                title="Grounded Chat Probes",
                intro=(
                    "Pass/fail per labelled question against the reference graph: answer "
                    "from the graph, name nothing outside the retrieved context, lead with "
                    "the right entity, decline when the sources do not support an answer. "
                    "Headline = tier-weighted pass rate (single-hop/paraphrase 1, "
                    "multi-hop/fine-grained 2, out-of-scope 3). Thinking on."
                ),
            )
        )

    body = "\n\n".join(sections)
    # one trailing newline, as a text file ends: the sweep, `benchmark run` and `benchmark show`
    # all write this string as is, and the repository's end-of-file hook rejected every one
    return preamble + body.rstrip("\n") + "\n"


def _is_probe_scored_chat(row: BenchmarkResult) -> bool:
    """Whether a chat row belongs to the chat probes rather than the judged table.

    Decided by provenance, not by the metrics: a failed probe-scored run has
    empty metrics and would otherwise land in the judged section. The chat
    dataset records ``judge_model`` in its extras (None = probe-scored);
    legacy rows written before that fall back to whether verdicts exist.
    """
    extras = row.extras or {}
    if "judge_model" in extras:
        return extras["judge_model"] is None
    return "verdicts" in (row.metrics or {})


def _cell(value: float | None, spec: str) -> str:
    """A table's number, or ``-`` for one that was not measured."""
    return "-" if value is None else format(value, spec)


def _render_overall_section(
    rows: list[BenchmarkResult],
    *,
    default_embedder: str | None,
    default_chat: str | None,
    weights: CompositeWeights | None,
) -> str:
    """Unified LLM leaderboard: per-dimension columns + sortable Overall."""
    comps = compute_extractor_composites(
        rows,
        default_embedder=default_embedder,
        default_chat=default_chat,
        weights=weights,
    )
    lines = [
        "## Overall Leaderboard",
        "",
        "| Rank | Model | Overall | Extraction | Retrieval | Chat | Speed | Cost |",
        "|------|-------|--------:|-----------:|----------:|-----:|------:|-----:|",
    ]

    for rank, c in enumerate(comps, start=1):
        d = c.dims
        lines.append(
            f"| {rank} | {c.model_label} | {c.overall:.1f} | "
            f"{_cell(d.extraction, '.1f')} | {_cell(d.retrieval, '.1f')} | "
            f"{_cell(d.chat, '.1f')} | {_cell(d.speed, '.1f')} | {_cell(d.cost, '.1f')} |"
        )
    bases = {tuple(c.basis) for c in comps}
    all_dims = {"extraction", "retrieval", "chat", "speed", "cost"}
    if bases and not all(set(b) == all_dims for b in bases):
        lines.append("")
        lines.append("> Overall basis varies by model (some dimensions not run).")
    lines.append("")
    return "\n".join(lines)


def _build_header_section(
    rows: list[BenchmarkResult], *, weights: CompositeWeights | None = None
) -> list[str]:
    """Build the title, run-metadata blurb, and any heterogeneity warnings.

    The metadata blurb pins ``COMPOSITE_VERSION`` and the per-dimension Overall
    weights so a rendered leaderboard is self-describing and reproducible.
    """
    dataset_ids = sorted({r.dataset_id for r in rows})
    model_ids = sorted({r.model_id for r in rows})
    # Pins describe only the rows the benchmark ran itself; harness-track rows
    # (an MCP client on its own settings) are named separately below.
    pinned = [r for r in rows if r.pins_applied]
    unpinned = sorted({r.model_label for r in rows if not r.pins_applied})
    seeds = sorted({r.seed for r in pinned if r.seed is not None})
    temps = sorted({r.temperature for r in pinned if r.temperature is not None})
    benchmark_versions = sorted({r.benchmark_version for r in rows})
    scorer_versions = sorted({r.scorer_version for r in rows})
    app_versions = sorted({r.app_version for r in rows if r.app_version})
    config_names = sorted({r.config_name for r in rows if r.config_name})
    user_datasets = sorted({r.dataset_id for r in rows if r.dataset_source == "user"})
    run_date = max(r.timestamp for r in rows).strftime("%Y-%m-%d")

    title_suffix = ""
    if config_names:
        title_suffix = " (config: " + ", ".join(config_names) + ")"

    lines: list[str] = [
        f"# ChaosCypher Extraction Benchmark - {run_date}{title_suffix}",
        "",
        (
            f"Benchmark v{','.join(benchmark_versions)} . "
            f"Scorer v{','.join(str(v) for v in scorer_versions)} . "
            + (f"ChaosCypher {','.join(app_versions)} . " if app_versions else "")
            + f"{len(dataset_ids)} datasets . {len(model_ids)} models . "
            + (
                f"thinking={','.join(_thinking_modes(pinned))} . "
                f"single shot . temp={','.join(str(t) for t in temps)} . "
                f"seed={','.join(str(s) for s in seeds)} . "
                if pinned
                else "pins not applied . "
            )
            + _composite_descriptor(weights)
        ),
        "",
    ]
    if unpinned and pinned:
        lines.append(
            "> NOTE pins above apply to locally run models only. Run inside an MCP "
            "client on its own settings (pins not applied): " + ", ".join(unpinned)
        )
        lines.append("")

    # Heterogeneous-version warnings.
    dataset_versions: dict[str, set[str]] = {}
    for r in rows:
        dataset_versions.setdefault(r.dataset_id, set()).add(r.dataset_version)
    mixed = [did for did, vs in dataset_versions.items() if len(vs) > 1]
    if mixed:
        lines.append(
            "> WARNING heterogeneous run: dataset_version mismatch on " + ", ".join(sorted(mixed))
        )
        lines.append("")
    if len(scorer_versions) > 1:
        lines.append(f"> WARNING heterogeneous run: scorer_version mismatch ({scorer_versions})")
        lines.append("")
    probe_mismatch = probe_comparability_findings(rows)
    if probe_mismatch:
        lines.append(
            "> WARNING the instruction-probe rows are not one measurement, do not rank them "
            "against each other: " + " / ".join(probe_mismatch)
        )
        lines.append("")
    for warning in _integrity_warnings(rows):
        lines.append(warning)
        lines.append("")
    if user_datasets:
        lines.append(
            "> NOTE includes user-overlay datasets (not reproducible from pip alone): "
            + ", ".join(user_datasets)
        )
        lines.append("")
    return lines


def _integrity_warnings(rows: list[BenchmarkResult]) -> list[str]:
    """Warn about rows that did not run to completion, or whose stages do not belong together.

    A chunk that ends on ``finish_reason == "length"`` was cut off mid-answer,
    and a truncated graph can outscore a complete one - measured 2026-09-22,
    ``gemma4:31b`` scored 72.09 truncated against 67.02 complete. Ranking such a
    row against clean ones without saying so is the same class of silent
    mislabelling as reporting a seed that was never applied.
    """
    warnings: list[str] = []
    truncated = sorted({r.model_label for r in rows if r.chunks_truncated})
    aborted = sorted({r.model_label for r in rows if r.chunks_aborted_by_loop})
    if truncated:
        warnings.append(
            "> WARNING truncated extraction (finish_reason=length) - scores are not "
            "comparable with complete runs: " + ", ".join(truncated)
        )
    if aborted:
        warnings.append(
            "> WARNING answers stopped by the output guard - partial graph: " + ", ".join(aborted)
        )
    unserved = sorted(
        {
            r.model_label
            for r in rows
            if ((r.extras or {}).get("served_graph") or {}).get("own") is False
        }
    )
    if unserved:
        warnings.append(
            "> WARNING extraction scored on one graph, retrieval and chat run over another the "
            "cache already held (--rebuild-graphs serves the new one): " + ", ".join(unserved)
        )
    builds: dict[str, set[str]] = {}
    for r in rows:
        embedder = (
            r.model_id if r.dataset_kind == "embedding" else (r.metrics or {}).get("embedder_id")
        )
        if embedder and (build := (r.extras or {}).get(INDEX_BUILD)):
            builds.setdefault(embedder, set()).add(str(build).removeprefix("sha256:")[:12])
    mixed = [f"{e} ({', '.join(sorted(b))})" for e, b in sorted(builds.items()) if len(b) > 1]
    if mixed:
        warnings.append(
            "> WARNING rows of one embedder searched indexes of different builds of it, or of an "
            "unrecorded one: " + "; ".join(mixed)
        )
    return warnings


def _display_label(r: BenchmarkResult) -> str:
    """Model label, marked when the row ran in an MCP client without the pins.

    The mark lists the client's reported settings (effort and thinking first)
    because they can move the score as much as the model does.
    """
    if r.pins_applied:
        return r.model_label
    parts = ["via MCP client", *format_harness_settings(r.harness_settings), "pins not applied"]
    return f"{r.model_label} [{', '.join(parts)}]"


def _thinking_modes(rows: list[BenchmarkResult]) -> list[str]:
    """Describe the thinking modes present, flagging rows the model ignored.

    Generated from the rows rather than written by hand: a methodology line
    typed into a document drifts from the code the moment anything changes,
    which is exactly how this benchmark came to claim a seed it never set.
    """
    modes = sorted({"on" if r.thinking else "off" for r in rows})
    if any(r.thinking_honoured is False for r in rows):
        modes.append("(UNHONOURED on some models)")
    return modes


def _composite_descriptor(weights: CompositeWeights | None) -> str:
    """Render the pinned composite version + per-dimension weight tuple.

    Falls back to the :class:`CompositeWeights` defaults when no weights were
    threaded through, so the rendered header is always reproducible.
    """
    w = weights or CompositeWeights()
    return (
        f"composite v{COMPOSITE_VERSION} . weights "
        f"extraction={w.extraction:.2f} "
        f"retrieval={w.retrieval:.2f} "
        f"chat={w.chat:.2f} "
        f"speed={w.speed:.2f} "
        f"cost={w.cost:.2f}"
    )


def _render_extraction_section(rows: list[BenchmarkResult]) -> str:
    """Render the extraction leaderboard section as Markdown."""
    dataset_ids = sorted({r.dataset_id for r in rows})

    aggs = aggregate_by_model(rows)
    completed = [a for a in aggs if a.mean_score is not None]
    incomplete = [a for a in aggs if a.mean_score is None]
    completed.sort(
        key=lambda a: (
            -(a.mean_score or 0.0),
            a.median_latency_ms_per_chunk_p50,
            a.total_cost_usd,
        )
    )

    lines: list[str] = ["## Extraction Leaderboard", ""]
    lines.extend(_build_headline_table(completed))
    lines.extend(_build_per_dataset_section(completed, dataset_ids, rows))
    lines.extend(_build_incomplete_section(incomplete))
    return "\n".join(lines)


def _build_headline_table(completed: list[ModelAggregate]) -> list[str]:
    """Render the ranked headline quality/speed/cost table."""
    lines: list[str] = [
        "| Rank | Model | Quality | Speed (ms/chunk p50) | Cost (run) | Notes |",
        "|------|-------|---------|---------------------|-----------:|-------|",
    ]
    for rank, a in enumerate(completed, start=1):
        notes = ""
        if a.failed_datasets:
            notes = f"failed: {', '.join(a.failed_datasets)}"
        cost_str = f"${a.total_cost_usd:.2f}" if a.total_cost_usd > 0 else "$0.00"
        mean_score = a.mean_score
        assert mean_score is not None
        lines.append(
            f"| {rank} | {a.model_label} | {mean_score:.1f} | "
            f"{a.median_latency_ms_per_chunk_p50:,} | {cost_str} | {notes} |"
        )
    lines.append("")
    return lines


def _build_per_dataset_section(
    completed: list[ModelAggregate],
    dataset_ids: list[str],
    rows: list[BenchmarkResult],
) -> list[str]:
    """Render the per-dataset drill-down table; empty when no datasets."""
    if not dataset_ids:
        return []
    lines: list[str] = [
        "## Per-dataset scores",
        "",
        "| Model | " + " | ".join(dataset_ids) + " |",
        "|" + "------|" * (len(dataset_ids) + 1),
    ]
    scores_by_model_dataset: dict[tuple[str, str], BenchmarkResult] = {
        (r.model_id, r.dataset_id): r for r in rows
    }
    for a in completed:
        cells = [a.model_label]
        for did in dataset_ids:
            r = scores_by_model_dataset.get((a.model_id, did))
            if r is None:
                cells.append("-")
            elif not r.success:
                cells.append(f"failed: {r.error}")
            else:
                cells.append(f"{r.headline_score:.1f}")
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    return lines


def _build_incomplete_section(incomplete: list[ModelAggregate]) -> list[str]:
    """Render the "did not complete" section; empty when all models completed."""
    if not incomplete:
        return []
    lines: list[str] = ["## Did not complete", ""]
    lines.extend(
        f"- **{a.model_label}** - failed on all datasets: {', '.join(a.failed_datasets)}"
        for a in incomplete
    )
    lines.append("")
    return lines


def _render_probes_section(
    rows: list[BenchmarkResult],
    *,
    title: str = "Instruction Probes",
    intro: str | None = None,
) -> str:
    """Instruction-probe results: tier-weighted pass rate plus per-section rates.

    Each probe is pass/fail against a constructed passage, so unlike the
    extraction grade nothing here can be raised by emitting more output. The
    headline weights tiers easy 1 / medium 2 / hard 3 (ordinal difficulty, not a
    trade-off). Per-section columns show pass rates by tier so a reader can see
    *which* instructions a model fails, not just a number.
    """
    ok = sorted(
        (r for r in rows if r.success),
        key=lambda r: (-r.headline_score, r.latency_ms_per_chunk_p50),
    )
    lines: list[str] = [f"## {title}", ""]
    lines.append(
        intro
        or (
            "Pass/fail per probe on hand-written passages, run through the real "
            "extraction prompts and parser. Headline = tier-weighted pass rate "
            "(easy 1, medium 2, hard 3)."
        )
    )
    stamps = [probe_comparability(r) for r in rows if is_probe_row(r)]
    if stamps:
        lines.append("")
        lines.append(
            "Probe scorer "
            + ", ".join(sorted({s["scorer_version"] for s in stamps}))
            + "; prompt "
            + ", ".join(sorted({s["probe_prompt"] for s in stamps}))
            + "; output guard "
            + ", ".join(sorted({s["probe_guard"] for s in stamps}))
            + "; passages "
            + ", ".join(sorted({s["fixture"] for s in stamps}))
            + ". Rows compare only when all four are the same."
        )
    lines.append("")

    # Discover the (section, tier) columns present across rows, in stable order.
    tier_order = {"easy": 0, "medium": 1, "hard": 2}
    columns: list[tuple[str, str]] = []
    for r in ok:
        for sec, tiers in ((r.metrics or {}).get("section_rates") or {}).items():
            for tier in tiers:
                if (sec, tier) not in columns:
                    columns.append((sec, tier))
    columns.sort(key=lambda c: (c[0], tier_order.get(c[1], 9)))

    header = ["Rank", "Model", "Pass rate", "Probes"] + [f"{s} {t}" for s, t in columns]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "|".join(["-----:", "-----"] + ["-----:"] * (len(header) - 2)) + "|")
    labels = _labels_with_their_graph(rows)
    for i, r in enumerate(ok, 1):
        m = r.metrics or {}
        rates = m.get("section_rates") or {}
        cells = [
            str(i),
            labels[id(r)],
            f"{r.headline_score:.1f}%",
            f"{m.get('probes_passed', 0)}/{m.get('probes_total', 0)}",
        ]
        for sec, tier in columns:
            v = (rates.get(sec) or {}).get(tier)
            cells.append("-" if v is None else f"{v:.0f}%")
        lines.append("| " + " | ".join(cells) + " |")

    lines.extend(_did_not_complete(rows))
    return "\n".join(lines)


def _did_not_complete(rows: list[BenchmarkResult]) -> list[str]:
    """The line under a table naming the runs that failed: never ranked, a 0 there is no score."""
    failed = [r for r in rows if not r.success]
    if not failed:
        return []
    labels = _labels_with_their_graph(rows)
    return [
        "",
        "Did not complete: " + ", ".join(f"{labels[id(r)]} ({r.error})" for r in failed),
    ]


def _labels_with_their_graph(rows: list[BenchmarkResult]) -> dict[int, str]:
    """Each row's label by the row's ``id()``, with its extractor and embedder when one model has rows over several."""
    over = [
        tuple(str(v) for k in ("extractor_id", "embedder_id") if (v := (r.metrics or {}).get(k)))
        for r in rows
    ]
    labels = [_display_label(r) for r in rows]
    several = {
        label
        for label in labels
        if len({o for x, o in zip(labels, over, strict=True) if x == label}) > 1
    }
    return {
        id(r): f"{label} (over {', '.join(o)})" if label in several and o else label
        for r, label, o in zip(rows, labels, over, strict=True)
    }


def _render_embedding_section(rows: list[BenchmarkResult]) -> str:
    """Render the embedding leaderboard section as Markdown."""
    labels = _labels_with_their_graph(rows)
    ok = sorted((r for r in rows if r.success), key=lambda r: -r.headline_score)
    lines = [
        "## Embedding Leaderboard",
        "",
        "| Rank | Model | MRR | R@1 | R@3 | Skipped | Cost (USD) |",
        "|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(ok, start=1):
        m = r.metrics
        total_queries = m.get("queries_scored", 0) + m.get("queries_unresolved", 0)
        lines.append(
            f"| {i} | {labels[id(r)]} | {m.get('mrr', 0):.3f} | "
            f"{m.get('recall_at_1', 0):.2f} | {m.get('recall_at_3', 0):.2f} | "
            f"{m.get('queries_unresolved', 0)} / {total_queries} | "
            f"{r.cost_usd:.4f} |"
        )
    lines.extend(_did_not_complete(rows))
    return "\n".join(lines)


def _render_chat_section(rows: list[BenchmarkResult]) -> str:
    """Render the chat leaderboard section as Markdown; a score the row does not hold is ``-``."""
    labels = _labels_with_their_graph(rows)
    ok = sorted((r for r in rows if r.success), key=lambda r: -r.headline_score)
    lines = [
        "## Chat Leaderboard",
        "",
        "| Rank | Model | Faithfulness | Correctness | Refusal | Cost (USD) |",
        "|---|---|---|---|---|---|",
    ]
    judge_id = ""
    for i, r in enumerate(ok, start=1):
        m = r.metrics
        if not judge_id and m.get("judge_model"):
            judge_id = f"{m.get('judge_provider')}/{m.get('judge_model')}"
        lines.append(
            f"| {i} | {labels[id(r)]} | {_cell(m.get('faithfulness_avg'), '.2f')} | "
            f"{_cell(m.get('correctness_avg'), '.2f')} | "
            f"{_cell(m.get('refusal_correct_rate'), '.0%')} | "
            f"{r.cost_usd:.4f} |"
        )
    lines.extend(_did_not_complete(rows))
    if judge_id:
        lines.append("")
        lines.append(f"**Judge:** {judge_id}")
    return "\n".join(lines)


__all__ = ["ModelAggregate", "aggregate_by_model", "render_leaderboard"]
