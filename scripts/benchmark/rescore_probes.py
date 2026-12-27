# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Re-score a saved probe-benchmark run against the current probe fixture.

Usage (from the repo root):
    uv run python scripts/benchmark/rescore_probes.py [--reparse] [--queries FILE] [--allow-mixed] <results.json> <out.json> [SECTION]
    uv run python scripts/benchmark/rescore_probes.py --check <results.json>...

A sweep loads the probe fixture once at launch, so a checker fix or a re-tier
made while it runs is not reflected in its verdicts. Rows carry the raw
entities and relationships per probe, so the current checkers can be
re-applied in seconds instead of re-running the models for hours. With
SECTION (e.g. ``H``) only that section is scored; otherwise the probes the
run selected (``extras["selected_ids"]``), or all of them.

``--check`` rescores and writes nothing: it exits 1 and names the
extraction-probe rows an older scorer graded, whose verdicts a rescore would
move (``rebuild_board.sh`` asks before it regrades them).

With ``--reparse`` each extraction-probe record is first re-derived from its
saved ``raw_llm_response`` with the current line parser and entity filters
(``AIEntityExtractor.parse_harvest_outputs``), so a parser fix is reflected
without re-running the models. The raw text is the two passes joined by
``format_raw_harvest_response``; a record whose text does not split back
into exactly two passes cannot be reparsed.

An extraction-probe row scored before scorer version
:data:`REPARSE_BEFORE_VERSION` is refused without ``--reparse``, and so is one
with a record that cannot be reparsed (nothing is written then): its saved entities lack the ones the
pipeline of that time deleted, so the current checks on them would stamp a
version on verdicts it did not produce. A reparsed row records it
(``extras["reparsed"]``).

**No rescore makes up for a changed prompt.** The replies answered the prompt
of their run. Rows from before 2026-12-23 answered one without the packs'
guidance, exclusions and strict-type line, and stay "unrecorded"
(``results.probe_comparability``) next to a row that records its prompt: the
leaderboard warns and the exporter refuses to mix them. The same holds for the
output guard (``extras["probe_guard"]``, recorded since 2026-12-24): a reply the
guard of its time cut stays cut. Two more things a reparse cannot restore: the
relationships of an entity the old pipeline never listed in pass 2 were never
asked for, and an entity dropped then and kept now has none.

Every rescored row is stamped with the scorer's ``scorer_recipe`` (a hash of
its verdicts on fixed samples) next to ``scorer_version``, and the script
prints the version and recipe of the chat scorer it rescored with, so a
rescore names the behaviour it applied rather than only the hand-bumped
number (scorer v5 drifted under one number; 2026-10-06 audit, H3).

A chat row is rescored against the question file it was asked: the row's
``extras["queries_file"]`` (a holdout set), else its dataset's own fixture.
Rows of one file that asked different question files are refused, and so is
a row none of whose answers is a question of the file it is rescored with:
until 2026-10-06 (audit wave 2) a holdout row was rescored against the main
fixture, every verdict read "missing" and the script printed "0 changed".
``--queries FILE`` names the file for holdout rows from before the field.

Rows of one file that record different question-file contents
(``extras["queries_sha256"]``, audit wave 3: the file's name alone hid a
fixture edit between two runs) are refused unless ``--allow-mixed``; a
rescored chat row records the content it was rescored with as
``extras["rescored_queries_sha256"]`` next to the one it was asked.
"""

import asyncio
import logging
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import structlog

from chaoscypher_cli.benchmark.discovery import discover_datasets
from chaoscypher_cli.benchmark.probe_dataset import ProbeDataset, completion_counters
from chaoscypher_cli.benchmark.results import dump_results, load_results
from chaoscypher_cli.benchmark.scorers.probes import PROBE_SCORER_VERSION, rescore
from chaoscypher_core.benchmark.probes import (
    probe_chunk_kwargs,
    probe_harvest_limits,
    probe_parse_kwargs,
    probe_stack_inputs,
)
from chaoscypher_core.benchmark.results import (
    PROBE_PROMPT_KEY,
    current_app_version,
    is_probe_row,
)


REPARSE_BEFORE_VERSION = 2
"""Extraction-probe rows scored under this version are rescored from their raw replies only."""

_PASS1_HEADER = "=== PASS 1 (Entities) ===\n"
_PASS2_SEPARATOR = "\n\n=== PASS 2 (Relationships) ===\n"


def split_raw_harvest_response(raw: str) -> tuple[str, str] | None:
    """Split a saved ``raw_llm_response`` back into its pass-1 and pass-2 answers.

    Inverse of ``format_raw_harvest_response``. Returns None when the text
    does not start with the pass-1 header or carries the pass-2 separator
    other than exactly once (a model echoing the separator would make the
    split ambiguous).
    """
    if not raw.startswith(_PASS1_HEADER) or raw.count(_PASS2_SEPARATOR) != 1:
        return None
    pass1, _, pass2 = raw[len(_PASS1_HEADER) :].partition(_PASS2_SEPARATOR)
    return pass1, pass2


_INDEXED_LINE = re.compile(r"^(\s*(?:(?:[-*+]|\d+[.)])\s*)?R\|)([^|]*)\|([^|]*)\|")


def _shown_to_current(
    shown: list[dict[str, Any]], current: list[dict[str, Any]]
) -> dict[int, int | None]:
    """Where each entity pass 2 was shown stands in the reparsed list; None when it is gone.

    Both lists come from the same ``E|`` lines in the same order, so an
    entity is found by what its line said: the description and sentence, else
    the name, each current entity taken once.
    """

    def said(e: dict[str, Any]) -> tuple[str, str]:
        return str(e.get("description") or ""), str(e.get("sent_ref") or "")

    def name(e: dict[str, Any]) -> str:
        return str(e.get("name") or "").casefold()

    where: dict[int, int | None] = dict.fromkeys(range(len(shown)))
    free = set(range(len(current)))
    same_line = (
        lambda a, b: name(a) == name(b) and said(a) == said(b),
        lambda a, b: said(a)[0] != "" and said(a) == said(b),
        lambda a, b: name(a) == name(b),
    )
    for same in same_line:
        for i, entity in enumerate(shown):
            if where[i] is None:
                match = next((j for j in sorted(free) if same(entity, current[j])), None)
                if match is not None:
                    where[i] = match
                    free.discard(match)
    return where


def reindex_pass2(
    pass2: str, shown: list[dict[str, Any]], current: list[dict[str, Any]]
) -> tuple[str, int]:
    """Pass 2's ``R|`` lines renumbered from the list the model saw to the reparsed one.

    The model wrote its indices against the entities the pipeline of its run
    kept; the current filters keep others (a doubted entity is flagged, not
    deleted), so the same number names another entity. An index outside the
    shown list stays outside. A line naming an entity that is gone is left
    out. Returns the text and the count of lines left out.
    """
    where = _shown_to_current(shown, current)
    beyond = len(current)
    kept: list[str] = []
    lost = 0
    for line in pass2.splitlines():
        match = _INDEXED_LINE.match(line)
        fields = [f.strip() for f in match.groups()[1:]] if match else []
        if match is None or not all(f.isdigit() for f in fields):
            kept.append(line)
            continue
        ends = [where[i] if i < len(shown) else beyond + i - len(shown) for i in map(int, fields)]
        if None in ends:
            lost += 1
            continue
        kept.append(f"{match[1]}{ends[0]}|{ends[1]}|{line[match.end() :]}")
    return "\n".join(kept), lost


async def reparse_record(
    rec: dict[str, Any],
    probe: Any,
    extractor: Any,
    limits: Any,
    stack_inputs: dict[str, Any],
) -> bool:
    """Re-derive a probe record's parsed fields from its raw response, in place.

    Updates ``entities``, ``relationships``, ``parser_lines_dropped`` and
    ``invalid_relationship_count`` with the probe's own exclusions and type
    constraints and the probe plan's check inputs (``probe_chunk_kwargs``,
    ``probe_parse_kwargs``, ``limits`` from ``probe_harvest_limits``), as the
    probe runner passes them.
    The entities pass 2 was shown (the record's own until its first reparse)
    are kept as ``pass2_entities``: the indices of its ``R|`` lines count
    them, not the reparsed list (:func:`reindex_pass2`). Lines that name an
    entity the current filters drop are counted as ``pass2_lines_lost``.
    Returns False (record untouched) when the record has no usable raw text.
    """
    split = split_raw_harvest_response(str(rec.get("raw_llm_response") or ""))
    sentences = rec.get("sentences")
    if split is None or not isinstance(sentences, list):
        return False
    kw = probe_chunk_kwargs(probe, stack_inputs)

    async def parse(pass2: str) -> Any:
        return await extractor.parse_harvest_outputs(
            split[0],
            pass2,
            sentences=sentences,
            chunk_content=" ".join(sentences),
            numbered_text="",
            edge_templates_formatted="",
            limits=limits,
            **probe_parse_kwargs(kw),
        )

    shown = rec.setdefault("pass2_entities", rec.get("entities") or [])
    pass2, rec["pass2_lines_lost"] = reindex_pass2(split[1], shown, (await parse("")).entities)
    parsed = await parse(pass2)
    rec["entities"] = parsed.entities
    rec["relationships"] = parsed.relationships
    rec["parser_lines_dropped"] = parsed.parser_lines_dropped
    rec["invalid_relationship_count"] = parsed.invalid_relationship_count
    return True


async def reparse_rows(
    rows: list[Any], probes_by_id: dict[str, Any], packs: tuple[str, ...]
) -> None:
    """Reparse every extraction-probe record and print per-model entity-count changes.

    ``packs`` are the probe dataset's (``ProbeDataset.packs``): the checks
    read the vocabularies of the stack the probe prompt was built from.
    """
    from chaoscypher_core.services.sources.engine.extraction.domains.factory import (
        get_domain_registry,
    )
    from chaoscypher_core.services.sources.engine.extraction.domains.stack import DomainStack
    from chaoscypher_core.services.sources.engine.extraction.utils.ai_entities import (
        AIEntityExtractor,
    )
    from chaoscypher_core.settings import EngineSettings

    settings = EngineSettings()
    registry = get_domain_registry(settings, settings.current_database)
    stack_inputs = probe_stack_inputs(DomainStack.resolve(registry, packs), settings)
    extractor = AIEntityExtractor(settings=settings)
    limits = probe_harvest_limits(extractor, stack_inputs)
    for row in rows:
        records = (row.extras or {}).get("probes") or []
        tally: Counter[str] = Counter()
        for rec in records:
            probe = probes_by_id.get(str(rec.get("id")))
            if probe is None or rec.get("error"):
                continue  # not graded, or no reply to read: it fails either way
            before = len(rec.get("entities") or [])
            if not await reparse_record(rec, probe, extractor, limits, stack_inputs):
                tally["unsplittable"] += 1
                continue
            tally["reparsed"] += 1
            tally["lines_lost"] += rec["pass2_lines_lost"]
            after = len(rec["entities"])
            if after != before:
                tally["changed"] += 1
                tally["gained" if after > before else "lost"] += after - before
        if records:
            print(
                f"{row.model_label}: reparsed {tally['reparsed']}, entity count changed in "
                f"{tally['changed']} (+{tally['gained']} / {tally['lost']} entities), "
                f"unsplittable {tally['unsplittable']}, relationship lines whose entity is gone "
                f"{tally['lines_lost']}"
            )
            row.extras["reparsed"] = {
                "app_version": current_app_version(),
                "records": tally["reparsed"],
                "unsplittable": tally["unsplittable"],
                "from_scorer_version": (row.extras.get("reparsed") or {}).get(
                    "from_scorer_version", row.scorer_version
                ),
            }


def refuse_unreparsed(rows: list[Any]) -> None:
    """Stop when an extraction-probe row may not be given the current scorer version.

    A row scored before :data:`REPARSE_BEFORE_VERSION` needs every reply
    reparsed in this run (see the module docstring).

    Raises:
        SystemExit: Naming the rows, and what stands in the way: no reparse, or replies it
            could not read.
    """
    old = [
        row
        for row in rows
        if row.dataset_kind == "probes"
        and (row.extras or {}).get("probes")
        and row.scorer_version < REPARSE_BEFORE_VERSION
        and (row.extras.get("reparsed") or {}).get("unsplittable", 1)
    ]
    if not old:
        return
    unread = {
        r.model_label: r.extras["reparsed"]["unsplittable"] for r in old if r.extras.get("reparsed")
    }
    why = f"scored before probe scorer v{REPARSE_BEFORE_VERSION}, and "
    if unread:
        why += (
            "--reparse could not split every reply into its two passes ("
            + ", ".join(f"{model}: {n}" for model, n in sorted(unread.items()))
            + "). Such a row cannot be brought to the current scorer: take it out of the file"
        )
    else:
        why += "its raw replies must be read again: pass --reparse"
    msg = f"{', '.join(sorted({r.model_label for r in old}))}: {why}. Nothing was written"
    raise SystemExit(msg)


def check_scorer_versions(paths: list[Path]) -> None:
    """``--check``: stop when an older scorer graded an extraction-probe row of ``paths``.

    Raises:
        SystemExit: Naming each file and the scorer versions in it.
    """
    old = [
        f"{path.name} (v{', v'.join(str(v) for v in sorted(versions))})"
        for path in paths
        if (
            versions := {
                r.scorer_version
                for r in load_results(path)
                if is_probe_row(r) and r.scorer_version < PROBE_SCORER_VERSION
            }
        )
    ]
    if old:
        msg = f"graded before probe scorer v{PROBE_SCORER_VERSION}: {', '.join(old)}"
        raise SystemExit(msg)


def warn_old_prompts(rows: list[Any]) -> None:
    """Say which rescored rows answered a prompt nobody recorded: a rescore does not change that."""
    old = sorted(
        {
            r.model_label
            for r in rows
            if is_probe_row(r) and not (r.extras or {}).get(PROBE_PROMPT_KEY)
        }
    )
    if old:
        print(
            "WARNING answered the probe prompt from before 2026-12-23 (no pack guidance, "
            "exclusions or strict-type line): not comparable with a newer run, whatever scorer "
            f"graded them ({', '.join(old)})"
        )


def main() -> None:
    """Rescore every row of the results file and write the updated copy."""
    args = sys.argv[1:]
    if args[:1] == ["--check"]:
        check_scorer_versions([Path(a) for a in args[1:]])
        return
    do_reparse = "--reparse" in args
    allow_mixed = "--allow-mixed" in args
    args = [a for a in args if a not in ("--reparse", "--allow-mixed")]
    override: Path | None = None
    if "--queries" in args:
        at = args.index("--queries")
        override = Path(args[at + 1])
        args = args[:at] + args[at + 2 :]
    src, out = Path(args[0]), Path(args[1])
    section = args[2] if len(args) > 2 else None
    dataset = next(d for d in discover_datasets() if isinstance(d, ProbeDataset))
    rows = load_results(src)
    if do_reparse:
        # The parser and filters log every line and drop; thousands of
        # records would bury the per-model summary.
        structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))
        asyncio.run(reparse_rows(rows, {p.id: p for p in dataset.probes}, dataset.packs))
    refuse_unreparsed(rows)
    changed = 0
    chat_recipes: set[str] = set()
    chat_rows = [r for r in rows if r.dataset_kind == "chat" and (r.extras or {}).get("per_query")]
    mixed = mixed_question_contents(chat_rows)
    if mixed:
        if not allow_mixed:
            msg = f"{mixed}; rescore each set on its own, or pass --allow-mixed"
            raise SystemExit(msg)
        print(f"WARNING (--allow-mixed) {mixed}")
    chat_questions = _chat_questions(chat_rows, override)
    for row in rows:
        extras = row.extras or {}
        if row.dataset_kind == "chat" and extras.get("per_query"):
            changed += _rescore_chat(row, *chat_questions(row))
            if _is_probe_scored(row):
                chat_recipes.add(f"v{row.scorer_version} recipe {row.scorer_recipe}")
            continue
        if not extras.get("probes"):
            continue
        selected = set(extras.get("selected_ids") or [])
        probes = [
            p
            for p in dataset.probes
            if (section is None or p.section == section) and (not selected or p.id in selected)
        ]
        before = {v["id"]: v["passed"] for v in row.metrics.get("verdicts", [])}
        result = rescore(row, probes)
        flips = [
            f"{v['id']}:{'P' if before[v['id']] else 'F'}->{'P' if v['passed'] else 'F'}"
            for v in result.metrics["verdicts"]
            if v["id"] in before and before[v["id"]] != v["passed"]
        ]
        if flips:
            changed += 1
            print(f"{row.model_label}: {', '.join(flips)}")
        row.metrics = result.metrics
        row.headline_score = result.headline_score
        row.scorer_version = PROBE_SCORER_VERSION
        row.scorer_recipe = result.metrics.get("scorer_recipe")
        row.chunks_truncated, row.chunks_aborted_by_loop = completion_counters(extras["probes"])
    dump_results(rows, out)
    warn_old_prompts(rows)
    print(f"rescored {len(rows)} rows ({changed} changed) -> {out}")
    if chat_recipes:
        # the behaviour that produced the new verdicts, not only the hand-bumped number
        print(f"chat probe scorer: {', '.join(sorted(chat_recipes))}")


def mixed_question_contents(rows: list[Any]) -> str | None:
    """Why the chat rows were asked different question-file contents; None when they were not.

    Compares the recorded ``extras["queries_sha256"]`` of the rows that record
    one (:func:`~chaoscypher_core.benchmark.results.recorded_queries_sha256`).
    """
    from chaoscypher_core.benchmark.results import recorded_queries_sha256

    seen: dict[str, list[str]] = {}
    for row in rows:
        digest = recorded_queries_sha256(row)
        if digest is not None:
            seen.setdefault(digest, []).append(row.model_label)
    if len(seen) < 2:
        return None
    detail = "; ".join(f"{d[:12]}: {len(m)} row(s)" for d, m in sorted(seen.items()))
    return f"rows asked different question-file contents ({detail})"


def _is_probe_scored(row: Any) -> bool:
    """Whether a chat row was scored by the chat probes rather than a judge.

    Probe-scored rows carry ``verdicts``; a failed or older probe run is
    recognised by having no judge and per-query records that kept the
    context the model saw (the probes need it; judged runs never stored it).
    """
    if "verdicts" in (row.metrics or {}):
        return True
    extras = row.extras or {}
    per_query = extras.get("per_query") or []
    return extras.get("judge_model") is None and any(
        isinstance(e, dict) and "context_text" in e for e in per_query
    )


def _chat_questions(rows: list[Any], override: Path | None) -> Any:
    """``row -> (questions, source, path)`` for the chat rows: the one question file they were asked.

    The file is each row's ``extras["queries_file"]`` when it is not the
    dataset's own (a holdout set), ``override`` for rows that record none,
    else the dataset fixture.

    Raises:
        SystemExit: When the rows asked different question files.
    """
    from chaoscypher_cli.benchmark.chat_dataset import dataset_queries_path
    from chaoscypher_cli.benchmark.discovery import load_dataset_bundle
    from chaoscypher_core.benchmark.queries import load_queries
    from chaoscypher_core.benchmark.results import (
        QuestionFileMismatchError,
        common_queries_file,
        row_corpus_id,
    )

    try:
        shared = common_queries_file(rows, dataset_queries_path, override=override)
    except QuestionFileMismatchError as exc:
        raise SystemExit(str(exc)) from exc
    loaded = load_queries(shared) if shared is not None else None

    def questions(row: Any) -> tuple[Any, str, Path | None]:
        """The question set, its name and its file for one row."""
        if loaded is not None:
            return loaded, str(shared), shared
        corpus_id = row_corpus_id(row)
        bundle = load_dataset_bundle(corpus_id)
        return bundle.queries, f"the {corpus_id} fixture", getattr(bundle, "queries_path", None)

    return questions


def _rescore_chat(
    row: Any,
    queries: Any = None,
    source: str = "the dataset fixture",
    queries_path: Path | None = None,
) -> int:
    """Re-apply the chat probe checks to a saved chat row; 1 if a verdict flipped.

    Judge-scored rows are left untouched: probe metrics would silently
    replace the judge's. ``queries`` is the question set the row was asked
    (:func:`_chat_questions`); without it, the dataset's own. ``queries_path``
    is its file, whose content hash the row records as ``rescored_queries_sha256``.

    Raises:
        SystemExit: When none of the row's answers is a question of ``queries``.
    """
    if not _is_probe_scored(row):
        print(f"{row.model_label}: judge-scored chat row, not rescored")
        return 0
    from chaoscypher_cli.benchmark.dataset import RawOutput
    from chaoscypher_cli.benchmark.discovery import load_dataset_bundle
    from chaoscypher_cli.benchmark.scorers.chat_probes import (
        CHAT_PROBE_SCORER_VERSION,
        ChatProbeScorer,
    )
    from chaoscypher_core.benchmark.chat_run import queries_file_sha256
    from chaoscypher_core.benchmark.results import unanswered_message

    if queries is None:
        queries = load_dataset_bundle(row.dataset_id.split("__chat__")[0]).queries
    if queries is None:
        return 0
    refusal = unanswered_message(row, {q.id for q in queries.queries}, source)
    if refusal:
        raise SystemExit(refusal)
    raw = RawOutput(
        entities=[],
        relationships=[],
        latency_ms=0,
        input_tokens=0,
        output_tokens=0,
        error=None,
        extras=row.extras,
    )
    before = {v["id"]: v["passed"] for v in row.metrics.get("verdicts", [])}
    result = ChatProbeScorer().score(raw, queries)
    flips = [
        f"{v['id']}:{'P' if before[v['id']] else 'F'}->{'P' if v['passed'] else 'F'}"
        for v in result.metrics["verdicts"]
        if v["id"] in before and before[v["id"]] != v["passed"]
    ]
    if flips:
        print(f"{row.model_label}: {', '.join(flips)}")
    row.metrics = result.metrics
    row.headline_score = result.headline_score
    row.scorer_version = CHAT_PROBE_SCORER_VERSION
    row.scorer_recipe = result.metrics.get("scorer_recipe")
    # the content the verdicts were scored with: hashed when it was parsed (audit wave 4)
    rescored_with = getattr(queries, "sha256", None) or (
        queries_file_sha256(queries_path) if queries_path is not None else None
    )
    if rescored_with is not None:
        row.extras = {**(row.extras or {}), "rescored_queries_sha256": rescored_with}
    return 1 if flips else 0


if __name__ == "__main__":
    main()
