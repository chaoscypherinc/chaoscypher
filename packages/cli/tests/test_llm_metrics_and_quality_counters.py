# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Regression tests for LLM-metrics + quality-counter persistence.

LLM metrics: ``compute_llm_summary`` returns an ``llm_*``-prefixed
dict; callers (CLI extract step, extraction_finalizer) pass it to
``update_source_columns`` which writes the columns directly with
loud-failure on typos. Tests below pin both the summary shape and
the round-trip into SourceRow.

Bug 8 (still under investigation): All 40 quality counters (loader /
cleaner / chunking / LLM / post-extraction / commit / search) stayed
at 0 on a run that exercised extraction end-to-end. Possibly the CLI
extract step is not calling ``increment_quality_counter`` at the
relevant drop sites (orphan-filter, structural-filter, etc.). This
file pins the helper's contract; a follow-up needs to audit each
drop site.
"""

from __future__ import annotations

import ast
from collections.abc import Generator
from pathlib import Path

import pytest
from sqlmodel import SQLModel


# ---------------------------------------------------------------------------
# Fixtures — real SqliteAdapter against tmp_path. Mirrors the canonical
# pattern at packages/core/tests/unit/adapters/sqlite/conftest.py so any
# future refactor of the core fixture is the single point of update.
# ---------------------------------------------------------------------------


@pytest.fixture
def sqlite_adapter(tmp_path: Path) -> Generator:  # type: ignore[type-arg]
    """Per-test file-backed ``SqliteAdapter`` with all tables created.

    Same setup as packages/core/tests/unit/adapters/sqlite/conftest.py's
    ``sqlite_adapter`` fixture — duplicated here so this CLI suite stays
    self-contained.
    """
    from chaoscypher_core.adapters.sqlite.adapter import SqliteAdapter
    from chaoscypher_core.adapters.sqlite.engine import get_engine

    db_dir = tmp_path / "metrics-test-db"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "app.db"

    engine = get_engine(str(db_path))
    SQLModel.metadata.create_all(engine, checkfirst=True)

    adapter = SqliteAdapter(str(db_path), database_name="default")
    adapter.connect()
    try:
        yield adapter
    finally:
        adapter.disconnect()


def _seed_source(adapter, source_id: str = "src_metrics_test") -> str:
    """Insert a minimal SourceRow so update_source_columns has a target."""
    adapter.upload_source(
        source_id=source_id,
        database_name="default",
        filename=f"{source_id}.txt",
        file_content=b"placeholder",
        staging_dir="/tmp/staging-metrics-test",
    )
    return source_id


# ---------------------------------------------------------------------------
# Bug 7: collector summary key mismatch silently drops every metric
# ---------------------------------------------------------------------------


def test_compute_llm_summary_returns_llm_prefixed_keys(sqlite_adapter) -> None:  # type: ignore[no-untyped-def]
    """``compute_llm_summary`` must emit ``llm_*`` prefixed keys that
    match SourceRow columns. This is the helper the CLI SHOULD be using
    (Bug 7 fix); the test fails if the prefix ever drops away.
    """
    source_id = _seed_source(sqlite_adapter)

    # No metrics persisted yet — summary should be all-zero but the
    # SHAPE (keys) is what we're pinning.
    summary = sqlite_adapter.compute_llm_summary(source_id=source_id, database_name="default")

    # The 15 ``llm_*``-prefixed keys that map to SourceRow columns. The
    # ``extraction_mode`` key is also emitted by the non-empty code path
    # (line 297 of mixins/llm_metrics.py) but is conditional, so we
    # don't include it in the must-have set.
    expected_keys = {
        "llm_total_calls",
        "llm_successful_calls",
        "llm_failed_calls",
        "llm_retry_calls",
        "llm_first_try_successes",
        "llm_retry_successes",
        "llm_permanent_failures",
        "llm_total_input_tokens",
        "llm_total_output_tokens",
        "llm_wasted_tokens",
        "llm_avg_call_duration_ms",
        "llm_total_duration_ms",
        "llm_estimated_cost_usd",
        "llm_error_counts",
        "llm_model",
    }
    assert expected_keys.issubset(set(summary.keys())), (
        f"compute_llm_summary is missing llm_*-prefixed keys. Got: "
        f"{sorted(summary.keys())}. Missing: {sorted(expected_keys - set(summary.keys()))}"
    )


def test_collector_summary_uses_unprefixed_keys() -> None:
    """``LLMMetricsCollector.get_summary()`` emits keys WITHOUT ``llm_``
    prefix. Callers must route through ``compute_llm_summary`` (which
    DOES emit the prefixed keys) before passing to update_source_columns
    — otherwise the unprefixed keys would raise ValueError. Pinning
    the collector's output shape so the contract stays explicit.
    """
    from chaoscypher_core.analytics.llm_metrics import LLMMetricsCollector

    collector = LLMMetricsCollector(provider="ollama", model="qwen3:30b")
    collector.record_attempt(
        success=True,
        was_retry=False,
        input_tokens=100,
        output_tokens=50,
        duration_ms=1500,
    )

    summary = collector.get_summary()

    # The shape that's wrong-for-source-row but right-for-other-callers.
    assert "total_calls" in summary
    assert "total_input_tokens" in summary
    assert "model" in summary
    # And critically: no llm_ prefix on these.
    assert "llm_total_calls" not in summary
    assert "llm_total_input_tokens" not in summary
    assert "llm_model" not in summary


def test_update_source_columns_raises_on_typoed_keys(
    sqlite_adapter,
) -> None:  # type: ignore[no-untyped-def]
    """Typo'd column names raise ValueError instead of being silently dropped.

    The previous ``update_source_llm_summary`` was a setattr loop guarded
    by ``hasattr(source, key)`` — it silently filtered unknown keys.
    The replacement (``update_source_columns``) raises ValueError so
    typos fail loudly.
    """
    source_id = _seed_source(sqlite_adapter)

    # Pre-fix this dict would have been silently dropped (no llm_ prefix
    # on the keys). After the fix, the unknown column names raise.
    unprefixed_summary = {
        "total_calls": 8,
        "successful_calls": 8,
    }

    with pytest.raises(ValueError, match="unknown field"):
        sqlite_adapter.update_source_columns(
            source_id=source_id,
            database_name="default",
            updates=unprefixed_summary,
        )


def test_update_source_columns_persists_llm_prefixed_keys(
    sqlite_adapter,
) -> None:  # type: ignore[no-untyped-def]
    """``llm_``-prefixed keys persist correctly via update_source_columns.

    This is the canonical CLI / extraction-finalizer call shape after
    the rip-and-replace of update_source_llm_summary.
    """
    source_id = _seed_source(sqlite_adapter)

    prefixed_summary = {
        "llm_total_calls": 8,
        "llm_successful_calls": 8,
        "llm_failed_calls": 0,
        "llm_total_input_tokens": 12_000,
        "llm_total_output_tokens": 17_921,
        "llm_model": "qwen3:30b-instruct",
    }

    sqlite_adapter.update_source_columns(
        source_id=source_id,
        database_name="default",
        updates=prefixed_summary,
    )

    import sqlite3

    db_path = sqlite_adapter.db_path
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT llm_total_calls, llm_total_input_tokens, llm_total_output_tokens, "
        "llm_model FROM sources WHERE id=?",
        (source_id,),
    ).fetchone()
    con.close()

    llm_total_calls, llm_total_input, llm_total_output, llm_model = row
    assert llm_total_calls == 8
    assert llm_total_input == 12_000
    assert llm_total_output == 17_921
    assert llm_model == "qwen3:30b-instruct"


def test_extract_finalizer_pipeline_persists_llm_metrics_to_source_row(
    sqlite_adapter,
) -> None:  # type: ignore[no-untyped-def]
    """The fixed extract→finalize sequence: persist call metrics,
    aggregate via compute_llm_summary, write the llm_-prefixed dict
    back to the source row. After Bug 7's fix, the CLI's extract step
    does exactly this — and the source row's llm_* columns reflect the
    real LLM activity.

    The test mirrors what the fixed extract code does without standing
    up a fake LLM provider: persist canned ``LLMCallMetric`` rows,
    invoke the same two adapter calls the CLI now makes, then
    round-trip the source row via raw SQL to check every column the
    UI displays.
    """
    source_id = _seed_source(sqlite_adapter, "src_e2e_metrics")

    # Mirror what extract_entities does — write per-call metric rows
    # (would normally come from the LLM provider's metrics_collector).
    # create_llm_call_metrics_batch takes dicts shaped like
    # ``LLMMetricsCollector.get_all_attempts()`` output, which the
    # adapter coerces into LLMCallMetric SQLModel rows internally.
    metrics = [
        {
            "id": f"call_{i}",
            "source_id": source_id,
            "database_name": "default",
            "operation_type": "entity_extraction",
            "call_sequence": 1,
            "provider": "ollama",
            "model": "qwen3:30b-instruct",
            "success": True,
            "was_retry": False,
            "input_tokens": 1_200,
            "output_tokens": 2_500,
            "duration_ms": 18_000,
        }
        for i in range(8)
    ]
    sqlite_adapter.create_llm_call_metrics_batch(metrics)

    # Fixed CLI flow: compute the llm_-prefixed summary, then persist it
    # via update_source_columns (matches extraction_finalizer + CLI extract).
    llm_summary = sqlite_adapter.compute_llm_summary(source_id=source_id, database_name="default")
    sqlite_adapter.update_source_columns(
        source_id=source_id,
        database_name="default",
        updates=llm_summary,
    )

    # Check the row reflects the LLM activity. Pre-fix this would have
    # all stayed at 0.
    import sqlite3

    con = sqlite3.connect(sqlite_adapter.db_path)
    row = con.execute(
        "SELECT llm_total_calls, llm_successful_calls, llm_total_input_tokens, "
        "llm_total_output_tokens, llm_total_duration_ms, llm_model "
        "FROM sources WHERE id=?",
        (source_id,),
    ).fetchone()
    con.close()

    total_calls, successful, in_tokens, out_tokens, duration, model = row
    assert total_calls == 8, (
        f"llm_total_calls={total_calls} after 8 LLM calls. If 0, Bug 7 "
        "regressed — extract is again writing unprefixed keys."
    )
    assert successful == 8
    assert in_tokens == 8 * 1_200
    assert out_tokens == 8 * 2_500
    assert duration == 8 * 18_000
    assert model == "qwen3:30b-instruct"


# ---------------------------------------------------------------------------
# Bug 8: quality counters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_increment_quality_counter_persists_to_source_row(
    sqlite_adapter,
) -> None:  # type: ignore[no-untyped-def]
    """The ``increment_quality_counter`` helper must actually increment
    the named column on the source row.

    Bug 8 root cause is unknown today — the symptom is all 40 counters
    stay at 0. This unit test pins the helper's contract so we can rule
    OUT a broken helper. If this passes but counters stay 0 in real
    runs, the bug is at the call sites (CLI doesn't call the helper).
    """
    from chaoscypher_core.services.quality.counters import (
        QualityCounter,
        increment_quality_counter,
    )

    source_id = _seed_source(sqlite_adapter, "src_quality_test")

    await increment_quality_counter(
        adapter=sqlite_adapter,
        source_id=source_id,
        database_name="default",
        counter=QualityCounter.ORPHAN_ENTITIES_FILTERED,
        n=5,
    )

    # Round-trip via raw SQL because get_file projects extraction_results
    # away but should still include all counter columns.
    import sqlite3

    db_path = sqlite_adapter.db_path
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT orphan_entities_filtered FROM sources WHERE id=?",
        (source_id,),
    ).fetchone()
    con.close()

    assert row[0] == 5, (
        f"increment_quality_counter wrote {row[0]} into "
        f"orphan_entities_filtered (expected 5). If 0, the helper is "
        "broken — Bug 8 lives in the helper, not the call sites."
    )


@pytest.mark.asyncio
async def test_increment_quality_counter_is_additive(
    sqlite_adapter,
) -> None:  # type: ignore[no-untyped-def]
    """Calling the helper twice should add to the existing counter
    (e.g., a chunk-level dedup increments 3 then 2 — final value 5).
    """
    from chaoscypher_core.services.quality.counters import (
        QualityCounter,
        increment_quality_counter,
    )

    source_id = _seed_source(sqlite_adapter, "src_quality_additive")

    await increment_quality_counter(
        adapter=sqlite_adapter,
        source_id=source_id,
        database_name="default",
        counter=QualityCounter.DEDUP_ENTITIES_MERGED,
        n=3,
    )
    await increment_quality_counter(
        adapter=sqlite_adapter,
        source_id=source_id,
        database_name="default",
        counter=QualityCounter.DEDUP_ENTITIES_MERGED,
        n=2,
    )

    import sqlite3

    db_path = sqlite_adapter.db_path
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT dedup_entities_merged FROM sources WHERE id=?",
        (source_id,),
    ).fetchone()
    con.close()

    assert row[0] == 5, (
        f"increment_quality_counter is not additive: got {row[0]} after two increments of 3 + 2."
    )


@pytest.mark.asyncio
async def test_increment_quality_counter_unknown_source_is_a_noop(
    sqlite_adapter,
) -> None:  # type: ignore[no-untyped-def]
    """An unknown source_id must not raise.

    The underlying UPDATE matches zero rows and returns normally (SQLite
    accepts a 0-row UPDATE), so this pins the success path's tolerance of
    a missing row — the swallow-and-log branch is exercised separately
    below with an adapter that actually raises.
    """
    from chaoscypher_core.services.quality.counters import (
        QualityCounter,
        increment_quality_counter,
    )

    await increment_quality_counter(
        adapter=sqlite_adapter,
        source_id="does-not-exist",
        database_name="default",
        counter=QualityCounter.ORPHAN_ENTITIES_FILTERED,
        n=1,
    )


@pytest.mark.asyncio
async def test_increment_quality_counter_swallows_and_logs_adapter_failure() -> None:
    """Per docstring: failures are logged at WARNING and swallowed.

    Drives the except branch with an adapter whose UPDATE genuinely
    raises (e.g. a closed/broken session), pinning both halves of the
    best-effort contract: no exception escapes to the pipeline, and the
    failure is not silent.
    """
    from unittest.mock import MagicMock, patch

    from chaoscypher_core.services.quality import counters as counters_module
    from chaoscypher_core.services.quality.counters import (
        QualityCounter,
        increment_quality_counter,
    )

    broken_adapter = MagicMock()
    broken_adapter.increment_source_counter.side_effect = RuntimeError("session is closed")

    with patch.object(counters_module, "logger") as mock_logger:
        await increment_quality_counter(
            adapter=broken_adapter,
            source_id="src-broken",
            database_name="default",
            counter=QualityCounter.ORPHAN_ENTITIES_FILTERED,
            n=1,
        )

    broken_adapter.increment_source_counter.assert_called_once()
    mock_logger.warning.assert_called_once()
    assert mock_logger.warning.call_args.args[0] == "quality_counter_increment_failed"


# ---------------------------------------------------------------------------
# Bug 8 audit: which counter sites are CLI-reachable and which are queue-only.
#
# Findings (May 2026): the 40 quality counters are wired in two halves:
#
#   * ~11 increment sites live under ``chaoscypher_core/services/`` —
#     these are reachable from BOTH the CLI's direct path and Cortex's
#     queue path.
#   * ~19 increment sites live under ``chaoscypher_core/operations/``
#     (indexing_handler, import_service, chunk_extraction_service,
#     extraction_finalizer) — these are invoked ONLY from the queue
#     worker. The CLI's index_file / extract_entities call shallower
#     Core helpers that bypass these paths entirely.
#
# Net effect: every CLI run has ~19 quality counters permanently at 0,
# regardless of input. The Cortex/Neuron flow gets the full set. A
# proper fix would migrate the operations/ increments down into the
# shared services/ helpers so both paths emit the same metrics.
#
# The test below pins this asymmetry as a known architectural gap so
# (a) anyone investigating "CLI counters are 0" finds this trail of
# breadcrumbs, and (b) when someone migrates the increments, the count
# baselines become canaries that surface the change.
# ---------------------------------------------------------------------------


def _call_name(call: ast.Call) -> str | None:
    """The called name of ``call`` (``f(...)`` or ``obj.f(...)``)."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


def _forwarders(tree: ast.AST) -> tuple[set[str], set[int]]:
    """The forwarding helpers ``tree`` defines, and the ids of their own forwarding calls."""
    forwarders: set[str] = set()
    forwarding: set[int] = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        params = {a.arg for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)}
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and _call_name(node) == "increment_quality_counter":
                counter = next((k.value for k in node.keywords if k.arg == "counter"), None)
                if isinstance(counter, ast.Name) and counter.id in params:
                    forwarders.add(fn.name)
                    forwarding.add(id(node))
    return forwarders, forwarding


def counter_increment_sites(
    source: str, where: str = "<source>", helpers: frozenset[str] = frozenset()
) -> list[str]:
    """Every place ``source`` increments a quality counter, as ``where:line``.

    A site is a call of ``increment_quality_counter``, or of a forwarding
    helper: a function whose ``increment_quality_counter`` call passes
    ``counter=`` one of the helper's own parameters (the CLI's
    ``_increment_counter``), of the same module or one of ``helpers``, which
    other modules define and this one may import. A forwarding
    call is the helper's body, not a site; each call of the helper is one.
    The counter itself may be any expression (a literal, a conditional, a
    loop variable): until 2026-10-08 the audit counted the literal
    ``counter=QualityCounter.X``, so the keep-flag work's computed counters
    (``evidence_validator``'s kept-or-dropped choice) and the helper's
    positional calls fell out of the count with no site lost.
    """
    tree = ast.parse(source)
    forwarders, forwarding = _forwarders(tree)
    forwarders |= helpers
    return [
        f"{where}:{node.lineno}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (_call_name(node) == "increment_quality_counter" and id(node) not in forwarding)
            or _call_name(node) in forwarders
        )
    ]


def _sites_under(root: Path) -> list[str]:
    """:func:`counter_increment_sites` of every module under ``root``."""
    sources = {str(p): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*.py"))}
    helpers = frozenset(
        name for source in sources.values() for name in _forwarders(ast.parse(source))[0]
    )
    return [
        site
        for path, source in sources.items()
        for site in counter_increment_sites(source, path, helpers)
    ]


def test_the_site_audit_counts_through_a_forwarding_helper() -> None:
    """A helper's callers are the sites, whatever expression names the counter; its body is not."""
    source = (
        "async def _count(adapter, counter, n):\n"
        "    await increment_quality_counter(adapter=adapter, counter=counter, n=n)\n"
        "async def run(adapter, kept):\n"
        "    await _count(adapter, QualityCounter.A, 1)\n"
        "    await _count(adapter, QualityCounter.B, 2)\n"
        "    await increment_quality_counter(\n"
        "        adapter=adapter, counter=QualityCounter.C if kept else QualityCounter.D, n=1\n"
        "    )\n"
        "    for counter in (QualityCounter.E, QualityCounter.F):\n"
        "        await increment_quality_counter(adapter=adapter, counter=counter, n=1)\n"
    )
    assert sorted(counter_increment_sites(source)) == [
        "<source>:10",
        "<source>:4",
        "<source>:5",
        "<source>:6",
    ]


def test_quality_counter_sites_audit() -> None:
    """Pin the current counter-increment site layout.

    Three things the test catches:

    1. A new increment site appears under ``services/`` — the CLI gets
       a free upgrade. Test should be updated to reflect the new total.
    2. An increment site moves from ``operations/`` to ``services/`` —
       Bug 8 progress. Counts shift; update the constants.
    3. A site is removed entirely — counts shrink. Verify that's
       intentional (counter retired? site no longer reachable?).

    Sites are counted by :func:`counter_increment_sites` (calls, through
    forwarding helpers), the same way under every root.
    """
    # __file__ = packages/cli/tests/test_*.py
    # parents[2] = packages/
    packages_root = Path(__file__).parents[2]
    core_root = packages_root / "core" / "src" / "chaoscypher_core"
    assert core_root.exists(), f"core source root not found at {core_root}"

    services_count = len(_sites_under(core_root / "services"))
    operations_count = len(_sites_under(core_root / "operations"))

    # The CLI's OWN increment sites. Until 2026-09-29 this audit globbed
    # `packages/core` only, so the CLI site that #651 added
    # (`CLISourceProcessingService._record_integrity_counters`) was
    # structurally invisible to the test that exists to notice counter-site
    # changes — deleting it left this file's whole suite green. Behavioural
    # cover for that site lives in
    # `tests/unit/sources/test_integrity_counters_cli.py`; this baseline is
    # the canary for the site simply disappearing. Since 2026-10-08 the
    # CLI's calls of its `_increment_counter` helper are counted one by one
    # (truncated, loop-aborted, degenerate, failed permanently).
    cli_root = packages_root / "cli" / "src" / "chaoscypher_cli"
    assert cli_root.exists(), f"cli source root not found at {cli_root}"
    cli_count = len(_sites_under(cli_root))

    assert cli_count >= 4, (
        f"CLI-side counter call sites dropped to {cli_count} (expected >=4). "
        "The CLI extraction path records truncation / loop-abort / degenerate / "
        "permanent-failure counters directly; if one was retired, update this "
        "baseline and the behavioural tests in "
        "tests/unit/sources/test_integrity_counters_cli.py."
    )

    # CLI-reachable sites. Treat as a baseline — a real Bug 8 fix raises this.
    # 2026-10-08: 15 counted as calls. The branch base had 12 (every one a
    # literal); the keep-flag work made two evidence_validator sites choose
    # their counter (kept or dropped) and added three per-chunk flag counts
    # through ai_entities' `_count_flagged` (excluded names, unplaced types,
    # low plausibility), which the literal count missed (it read 10).
    # 2026-10-10: 17. The merge with main's one-write-per-drop fix made the
    # two evidence_validator sites four calls of its `_increment_counter`
    # helper (one write per counter: dropped and kept, entities and
    # relationships), counted through the helper like the CLI's.
    # 2026-10-11: 19. The known-entities guards add two `_count_flagged` calls in
    # ai_entities' `_filter_entities` (crossed aliases dropped, unevidenced known
    # names demoted), reachable from the CLI like every per-chunk filter.
    # 2026-12-23: 20. `quality/finalization.record_counts` writes what the filters of a
    # finalize did, for the queue, the CLI and MCP alike (it took over nine queue sites).
    # The failed semantic pass is one of those counts now, no site of its own: 19.
    # The commit's two orphan counts go through `record_counts` too: 17.
    assert services_count >= 17, (
        f"services/ counter sites dropped to {services_count} (expected >=17). "
        "If sites were retired, update the baseline. Otherwise something "
        "regressed."
    )

    # Queue-only sites. The "Bug 8 gap" — every one of these is a CLI
    # blind spot. Test will fail if the gap GROWS (more sites added to
    # operations/ without a mirror in services/), prompting a design
    # conversation.
    # PR 2 Task 10 (2026-05-13): baseline raised from 19 to 20 for the
    # VISION_PAGES_TRUNCATED counter in vision_operations_service. The
    # per-page vision handler is queue-only by design (LLM-bound on
    # QUEUE_LLM); the CLI vision path remains separate and emits its
    # own warnings rather than incrementing this counter.
    # 2026-05-21: baseline raised from 20 to 22 for the extraction-honesty
    # finalizer counters added in the model-gates campaign — both fire
    # only on the queue-bound failure path, so the CLI deliberately does
    # not see them.
    # Wave 4-5 (2026-05-23): baseline raised from 22 to 23 for the
    # VISION_PAGES_SAMPLED_QUICK_MODE counter in indexing_handler.
    # The Quick/Full toggle work-queue sampling lives on the indexing
    # handler which is queue-only by design (same vision pipeline as
    # the truncation counter); the CLI extraction path doesn't share
    # the vision sampling code, so deliberately not mirrored.
    # Audit wave 5 (2026-10-06): baseline raised from 23 to 24 for the
    # LLM_CHUNKS_ZERO_YIELD counter in the queue's chunk handler; the CLI path
    # increments the same counter on its own (no new blind spot).
    # 2026-10-08: counted as calls the baseline is 28, not 24. The literal
    # count missed four computed counters on main (chunk_extraction_service's
    # `_completion_counter`, indexing_handler's two `counter=counter` loops and
    # its `QualityCounter[counter_name]`: 27 calls at the additive-domains
    # base) and the additive-domains finalizer's loop over the type check's
    # kept counters (RELATIONSHIPS_UNMATCHED_LABEL_KEPT,
    # RELATIONSHIPS_TYPE_MISMATCH_KEPT).
    # 2026-12-23: 19. The finalizer's nine filter counters moved to
    # `quality/finalization.record_counts` in services/, which the CLI calls too; so does
    # the aggregator's count: 18.
    assert operations_count <= 18, (
        f"operations/ counter sites grew to {operations_count} (expected <=18). "
        "New queue-only counters extend the CLI's blind-spot gap. Either "
        "wire them in services/ instead (preferred), or update this baseline "
        "with a comment explaining why the CLI deliberately doesn't see them."
    )
