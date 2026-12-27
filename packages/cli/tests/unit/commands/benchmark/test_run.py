# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Tests for `chaoscypher benchmark run [NAME]`.

Covers config loading + flag overrides + orchestration glue. End-to-end
tests that hit a real LLM live in the Phase 7 smoke test, not here.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from chaoscypher_cli.commands.benchmark.run import _print_estimate, run


if TYPE_CHECKING:
    from collections.abc import Callable

    from chaoscypher_cli.benchmark.config import BenchmarkConfig


def _write_dataset(root: Path, pid: str) -> None:
    pdir = root / pid
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / f"{pid}.txt").write_text("x", encoding="utf-8")
    (pdir / "manifest.yaml").write_text(
        f"id: {pid}\nkind: extraction\nversion: '1.0'\ndomain: literary\ncorpus_path: {pid}.txt\n",
        encoding="utf-8",
    )


def _write_config(
    root: Path, name: str, datasets: list[str], *, with_commercial: bool = True
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    body = f'name: "{name}"\nseed: 42\ntemperature: 0.0\ndatasets:\n'
    for d in datasets:
        body += f"  - {d}\n"
    body += 'extractors:\n  - provider: ollama\n    model: local-model\n    label: "Local"\n'
    if with_commercial:
        body += '  - provider: openai\n    model: gpt-x\n    label: "GPT-X"\n'
    (root / f"{name}.yaml").write_text(body, encoding="utf-8")


def _patch_roots(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """Set up per-test built-in / user dataset and config roots."""
    builtin_ds = tmp_path / "builtin_datasets"
    user_ds = tmp_path / "user_datasets"
    builtin_cfg = tmp_path / "builtin_config"
    user_cfg = tmp_path / "user_config"
    return builtin_ds, user_ds, builtin_cfg, user_cfg


def _make_load_bundle_side_effect(builtin_ds: Path, user_ds: Path):
    """Return a side_effect callable that delegates to the real load_dataset_bundle."""

    def _side_effect(dataset_id: str) -> object:
        from chaoscypher_cli.benchmark.discovery import load_dataset_bundle

        return load_dataset_bundle(
            dataset_id,
            builtin_root=builtin_ds,
            user_root=user_ds,
        )

    return _side_effect


def test_run_loads_named_config_and_invokes_runner(tmp_path: Path):
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"])
    out_dir = tmp_path / "out"

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.run_benchmark",
            return_value=[],
        ) as mock_run,
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=[],
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--out", str(out_dir)])

    assert result.exit_code == 0, result.output
    mock_run.assert_called_once()
    kwargs = mock_run.call_args.kwargs
    assert [d.id for d in kwargs["datasets"]] == ["p1"]
    assert len(kwargs["models"]) == 2  # local + commercial
    assert kwargs["config_name"] == "extraction"


def test_run_default_name_is_extraction(tmp_path: Path):
    """`benchmark run` with no positional arg loads 'extraction'."""
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"], with_commercial=False)
    out_dir = tmp_path / "out"

    with (
        patch("chaoscypher_cli.commands.benchmark.run.run_benchmark", return_value=[]),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["--out", str(out_dir)])
    assert result.exit_code == 0, result.output


def test_run_local_only_filters_commercial(tmp_path: Path):
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"])
    out_dir = tmp_path / "out"

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.run_benchmark",
            return_value=[],
        ) as mock_run,
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=[],
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--local-only", "--out", str(out_dir)])
    assert result.exit_code == 0
    kwargs = mock_run.call_args.kwargs
    assert [m.provider for m in kwargs["models"]] == ["ollama"]


def test_run_dataset_flag_filters_to_one_dataset(tmp_path: Path):
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "keep_me")
    _write_dataset(builtin_ds, "skip_me")
    _write_config(builtin_cfg, "extraction", ["keep_me", "skip_me"], with_commercial=False)
    out_dir = tmp_path / "out"

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.run_benchmark",
            return_value=[],
        ) as mock_run,
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(
            run,
            ["extraction", "--dataset", "keep_me", "--out", str(out_dir)],
        )
    assert result.exit_code == 0
    kwargs = mock_run.call_args.kwargs
    assert [d.id for d in kwargs["datasets"]] == ["keep_me"]


def test_run_aborts_when_dataset_not_in_config(tmp_path: Path):
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"], with_commercial=False)
    out_dir = tmp_path / "out"

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(
            run,
            ["extraction", "--dataset", "nonexistent", "--out", str(out_dir)],
        )
    assert result.exit_code != 0
    assert "nonexistent" in result.output


def test_run_aborts_on_unknown_config_name(tmp_path: Path):
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    builtin_cfg.mkdir(parents=True, exist_ok=True)
    user_cfg.mkdir(parents=True, exist_ok=True)
    out_dir = tmp_path / "out"

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["nonexistent", "--out", str(out_dir)])
    assert result.exit_code != 0
    assert "nonexistent" in result.output


def test_run_aborts_when_registry_entry_missing(tmp_path: Path):
    """CLI aborts with a 'Missing registry' message when a commercial model lacks a price entry."""
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    # with_commercial=True writes openai/gpt-x which is not in the real registry.
    _write_config(builtin_cfg, "extraction", ["p1"], with_commercial=True)
    out_dir = tmp_path / "out"

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--out", str(out_dir)])

    assert result.exit_code != 0
    assert "Missing registry" in result.output


def test_run_local_only_skips_coverage_for_filtered_commercial(tmp_path: Path):
    """`--local-only` must not abort on an unpriced commercial model it will drop.

    The config has an unpriced commercial extractor (openai/gpt-x) alongside a
    local one. Without patching ``assert_registry_coverage``, a `--local-only`
    run scopes the coverage check to the surviving (local) models, so it runs
    rather than aborting on a model that won't execute.
    """
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"], with_commercial=True)
    out_dir = tmp_path / "out"

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.run_benchmark",
            return_value=[],
        ) as mock_run,
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--local-only", "--out", str(out_dir)])

    assert result.exit_code == 0, result.output
    assert "Missing registry" not in result.output
    kwargs = mock_run.call_args.kwargs
    assert [m.provider for m in kwargs["models"]] == ["ollama"]


def test_run_writes_json_and_markdown(tmp_path: Path):
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"], with_commercial=False)
    out_dir = tmp_path / "out"

    with (
        patch("chaoscypher_cli.commands.benchmark.run.run_benchmark", return_value=[]),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--out", str(out_dir)])
    assert result.exit_code == 0
    json_files = list(out_dir.glob("*.json"))
    md_files = list(out_dir.glob("*.md"))
    assert len(json_files) == 1
    assert len(md_files) == 2  # <timestamp>.md and latest.md
    assert (out_dir / "latest.md").exists()
    # Second-resolution stamp: two runs in one minute must not overwrite each other.
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{6}Z\.json", json_files[0].name), json_files[0].name


def test_run_reports_bad_dataset_without_traceback(tmp_path: Path):
    """A dataset the bundle loader rejects (a malformed manifest) is a clean abort,
    not a raw ValueError traceback (2026-09-24 llm audit).
    """
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_config(builtin_cfg, "extraction", ["broken"], with_commercial=False)

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=ValueError("manifest: only kind='extraction' supported as primary kind"),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--estimate"])
    assert result.exit_code != 0
    assert "Bad dataset" in result.output
    assert "Traceback" not in result.output


def test_estimate_prints_breakdown_and_exits(tmp_path: Path):
    """`bench run <cfg> --estimate` prints stage breakdown and exits without running."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True)
    cfg_path = cfg_dir / "full-estimate.yaml"
    cfg_path.write_text(
        "name: full-estimate\n"
        "datasets: [demo]\n"
        "extractors:\n"
        "  - {provider: ollama, model: a, label: A}\n"
        "embedders:\n"
        "  - {provider: ollama, model: b, label: B}\n"
        "chats:\n"
        "  - {provider: openai, model: c, label: C}\n"
        "judge:\n"
        "  provider: anthropic\n"
        "  model: claude-opus-4-7\n"
        "  label: J\n",
        encoding="utf-8",
    )
    ds_dir = tmp_path / "datasets" / "demo"
    ds_dir.mkdir(parents=True)
    (ds_dir / "demo.txt").write_text("text", encoding="utf-8")
    (ds_dir / "manifest.yaml").write_text(
        "id: demo\nkind: extraction\nversion: '1.0'\ndomain: technical\ncorpus_path: demo.txt\n",
        encoding="utf-8",
    )

    with (
        patch(
            "chaoscypher_cli.benchmark.config.builtin_config_root",
            return_value=tmp_path / "_no_builtin",
        ),
        patch(
            "chaoscypher_cli.benchmark.config.user_config_root",
            return_value=cfg_dir,
        ),
        patch(
            "chaoscypher_cli.benchmark.discovery.builtin_dataset_root",
            return_value=tmp_path / "_no_builtin_ds",
        ),
        patch(
            "chaoscypher_cli.benchmark.discovery.user_dataset_root",
            return_value=tmp_path / "datasets",
        ),
        # The registry-coverage gate now runs before --estimate returns (so
        # --estimate validates coverage as documented); these fake models
        # have no registry entries, so stub the gate for the breakdown test.
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=[],
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["full-estimate", "--estimate"])

    assert result.exit_code == 0, result.output
    assert "Stage 1" in result.output
    assert "Stage 2" in result.output
    assert "Stage 3" in result.output
    assert "extraction runs" in result.output


def test_rebuild_graphs_clears_cache(tmp_path: Path):
    """`--rebuild-graphs` clears the cache directory before running."""
    from chaoscypher_cli.benchmark.graph_cache import GraphCache

    cache_root = tmp_path / "workspace" / "graph_cache"
    cache_root.mkdir(parents=True)
    marker = cache_root / "marker.txt"
    marker.write_text("hello")
    assert marker.exists()

    cache = GraphCache(root=cache_root, dedup_embedder="exact")
    cache.clear()
    assert not marker.exists()


def _write_full_config_no_chats(root: Path, name: str, datasets: list[str]) -> None:
    """Write a full-mode config YAML (extractors + embedders, no chats/judge)."""
    root.mkdir(parents=True, exist_ok=True)
    body = f'name: "{name}"\nseed: 42\ntemperature: 0.0\ndatasets:\n'
    for d in datasets:
        body += f"  - {d}\n"
    body += (
        "extractors:\n"
        "  - provider: ollama\n    model: local-ext\n    label: LocalExt\n"
        "  - provider: openai\n    model: gpt-x\n    label: GPT-X\n"
        "embedders:\n"
        "  - provider: ollama\n    model: local-emb\n    label: LocalEmb\n"
        "  - provider: openai\n    model: text-emb-3\n    label: TextEmb3\n"
    )
    (root / f"{name}.yaml").write_text(body, encoding="utf-8")


def test_local_only_strips_commercial_models_in_full_mode(tmp_path: Path):
    """`--local-only` filters commercial extractors/embedders in full mode.

    Uses an extractors+embedders config (no chats/judge) to confirm that
    ``--local-only`` correctly prunes commercial models before the full
    orchestrator is called.
    """
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_full_config_no_chats(builtin_cfg, "full", ["p1"])
    out_dir = tmp_path / "out"

    captured_cfg: list[object] = []

    async def _fake_run_full(cfg: object, bundles: object, *, wiring: object, **_kwargs) -> list:
        captured_cfg.append(cfg)
        return []

    with (
        # run_full_benchmark and default_wiring are lazy-imported inside the
        # is_full_mode block, so patch them at their source module.
        patch(
            "chaoscypher_cli.benchmark.orchestrator.run_full_benchmark",
            side_effect=_fake_run_full,
        ),
        patch(
            "chaoscypher_cli.benchmark.orchestrator.default_wiring",
            return_value=object(),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.user_benchmark_root",
            return_value=tmp_path / "bench",
        ),
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=[],
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["full", "--local-only", "--out", str(out_dir)])

    assert result.exit_code == 0, result.output
    assert len(captured_cfg) == 1
    cfg_used: BenchmarkConfig = captured_cfg[0]  # type: ignore[assignment]
    # Only ollama extractors/embedders should survive --local-only.
    assert cfg_used.extractors is not None
    assert all(m.provider == "ollama" for m in cfg_used.extractors), (
        f"Expected only ollama extractors; got {[m.provider for m in cfg_used.extractors]}"
    )
    assert cfg_used.embedders is not None
    assert all(m.provider == "ollama" for m in cfg_used.embedders), (
        f"Expected only ollama embedders; got {[m.provider for m in cfg_used.embedders]}"
    )
    # No judge in this config.
    assert cfg_used.judge is None


def test_local_only_keeps_chats_when_commercial_judge_is_stripped(tmp_path: Path):
    """`--local-only` with chats and a commercial judge runs judge-less.

    The judge is optional (no judge = probe-scored chat stage), so stripping
    a commercial judge must not abort the run; the local chat models go to
    the orchestrator with ``judge=None``.
    """
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    builtin_cfg.mkdir(parents=True, exist_ok=True)
    (builtin_cfg / "chatty.yaml").write_text(
        'name: "chatty"\nseed: 42\ntemperature: 0.0\ndatasets:\n  - p1\n'
        "extractors:\n"
        "  - provider: ollama\n    model: local-ext\n    label: LocalExt\n"
        "chats:\n"
        "  - provider: ollama\n    model: local-chat\n    label: LocalChat\n"
        "  - provider: openai\n    model: gpt-x\n    label: GPT-X\n"
        "judge:\n  provider: anthropic\n  model: claude-judge\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    captured_cfg: list[object] = []

    async def _fake_run_full(cfg: object, bundles: object, *, wiring: object, **_kwargs) -> list:
        """Capture the config handed to the orchestrator."""
        captured_cfg.append(cfg)
        return []

    with (
        patch(
            "chaoscypher_cli.benchmark.orchestrator.run_full_benchmark",
            side_effect=_fake_run_full,
        ),
        patch(
            "chaoscypher_cli.benchmark.orchestrator.default_wiring",
            return_value=object(),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.user_benchmark_root",
            return_value=tmp_path / "bench",
        ),
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=[],
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["chatty", "--local-only", "--out", str(out_dir)])

    assert result.exit_code == 0, result.output
    assert len(captured_cfg) == 1
    cfg_used: BenchmarkConfig = captured_cfg[0]  # type: ignore[assignment]
    assert cfg_used.judge is None
    assert cfg_used.chats is not None
    assert [m.model for m in cfg_used.chats] == ["local-chat"]


def test_seed_and_temperature_flags_reach_full_mode_config(tmp_path: Path):
    """`--seed` / `--temperature` overrides must land on the config passed to
    run_full_benchmark (regression: full mode used the raw config values and
    silently ignored both flags).
    """
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_full_config_no_chats(builtin_cfg, "full", ["p1"])
    out_dir = tmp_path / "out"

    captured_cfg: list[object] = []

    async def _fake_run_full(cfg: object, bundles: object, *, wiring: object, **_kwargs) -> list:
        captured_cfg.append(cfg)
        return []

    with (
        patch(
            "chaoscypher_cli.benchmark.orchestrator.run_full_benchmark",
            side_effect=_fake_run_full,
        ),
        patch(
            "chaoscypher_cli.benchmark.orchestrator.default_wiring",
            return_value=object(),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.user_benchmark_root",
            return_value=tmp_path / "bench",
        ),
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=[],
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(
            run,
            ["full", "--seed", "7", "--temperature", "0.5", "--out", str(out_dir)],
        )

    assert result.exit_code == 0, result.output
    assert len(captured_cfg) == 1
    cfg_used: BenchmarkConfig = captured_cfg[0]  # type: ignore[assignment]
    assert cfg_used.seed == 7
    assert cfg_used.temperature == 0.5


def _invoke_full_capturing_cfg(
    tmp_path: Path, write_config: Callable[[Path, str, list[str]], None], args: list[str]
) -> tuple[Any, list[object]]:
    """Run ``benchmark run full ARGS`` with the orchestrator faked; (result, configs it got)."""
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    write_config(builtin_cfg, "full", ["p1"])
    captured_cfg: list[object] = []

    async def _fake_run_full(cfg: object, bundles: object, *, wiring: object, **_kwargs) -> list:
        captured_cfg.append(cfg)
        return []

    with (
        patch(
            "chaoscypher_cli.benchmark.orchestrator.run_full_benchmark",
            side_effect=_fake_run_full,
        ),
        patch("chaoscypher_cli.benchmark.orchestrator.default_wiring", return_value=object()),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.user_benchmark_root",
            return_value=tmp_path / "bench",
        ),
        patch("chaoscypher_cli.benchmark.models.assert_registry_coverage", return_value=[]),
    ):
        result = CliRunner().invoke(run, ["full", *args, "--out", str(tmp_path / "out")])
    return result, captured_cfg


def _write_full_config_with_chat(root: Path, name: str, datasets: list[str]) -> None:
    """A full-mode config with one local chat model and no judge (seed 42, no chat_seed)."""
    _write_full_config_no_chats(root, name, datasets)
    path = root / f"{name}.yaml"
    body = path.read_text(encoding="utf-8")
    body += "chats:\n  - provider: ollama\n    model: local-chat\n    label: LocalChat\n"
    path.write_text(body, encoding="utf-8")


def test_chat_seed_moves_the_chat_seed_only(tmp_path: Path):
    """Audit wave 4: `--seed` is the extraction seed (a new graph slot); `--chat-seed` is not."""
    result, captured = _invoke_full_capturing_cfg(
        tmp_path, _write_full_config_with_chat, ["--chat-seed", "43"]
    )
    assert result.exit_code == 0, result.output
    cfg_used: BenchmarkConfig = captured[0]  # type: ignore[assignment]
    assert (cfg_used.seed, cfg_used.chat_seed, cfg_used.chat_seed_or_seed) == (42, 43, 43)


def test_chat_seed_without_a_chat_stage_is_refused(tmp_path: Path):
    """A --chat-seed nothing decodes with would be a row seed that is not the flag's."""
    result, captured = _invoke_full_capturing_cfg(
        tmp_path, _write_full_config_no_chats, ["--chat-seed", "43"]
    )
    assert result.exit_code != 0 and "no chat stage" in result.output
    assert captured == []


def test_estimate_aborts_on_missing_registry_coverage(tmp_path: Path):
    """`--estimate` fails fast when a model lacks a registry price entry —
    the coverage gate runs before the estimate early-return, as documented.
    """
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"])

    with (
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=["openai/gpt-x"],
        ),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--estimate"])

    assert result.exit_code != 0
    assert "Missing registry price entries" in result.output


@pytest.mark.parametrize(("flags", "expected"), [([], False), (["--reuse-graph"], True)])
def test_reuse_graph_flag_reaches_run_full_benchmark(
    tmp_path: Path, flags: list[str], expected: bool
):
    """`--reuse-graph` is passed through as ``reuse_cached_graph`` (off by default)."""
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_full_config_no_chats(builtin_cfg, "full", ["p1"])
    out_dir = tmp_path / "out"

    captured: list[object] = []

    async def _fake_run_full(cfg: object, bundles: object, *, wiring: object, **kwargs) -> list:
        captured.append(kwargs.get("reuse_cached_graph"))
        return []

    with (
        patch(
            "chaoscypher_cli.benchmark.orchestrator.run_full_benchmark",
            side_effect=_fake_run_full,
        ),
        patch(
            "chaoscypher_cli.benchmark.orchestrator.default_wiring",
            return_value=object(),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.user_benchmark_root",
            return_value=tmp_path / "bench",
        ),
        patch(
            "chaoscypher_cli.benchmark.models.assert_registry_coverage",
            return_value=[],
        ),
    ):
        result = CliRunner().invoke(run, ["full", *flags, "--out", str(out_dir)])

    assert result.exit_code == 0, result.output
    assert captured == [expected]


def test_the_shipped_probes_config_runs(tmp_path: Path):
    """The docs give `benchmark run probes`; it aborted with "no dataset bundle with id 'probes'"."""
    with patch("chaoscypher_cli.commands.benchmark.run.run_benchmark", return_value=[]) as mock_run:
        result = CliRunner().invoke(run, ["probes", "--local-only", "--out", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    (dataset,) = mock_run.call_args.kwargs["datasets"]
    assert (dataset.id, dataset.kind) == ("probes", "probes")
    assert dataset.probes


@pytest.mark.parametrize("with_chat", [False, True], ids=["embedders", "chats"])
@pytest.mark.parametrize("pack", ["core", "user"])
def test_a_config_with_embedders_or_chats_refuses_a_probe_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pack: str, with_chat: bool
):
    """Probes have no corpus to embed or to ask about."""
    from chaoscypher_cli.benchmark.config import load_config

    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(tmp_path / "data"))
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    if pack == "user":
        (user_ds / "probes").mkdir(parents=True)
        (user_ds / "probes" / "manifest.yaml").write_text(
            "id: probes\nkind: probes\nversion: '1'\n", encoding="utf-8"
        )
    write = _write_full_config_with_chat if with_chat else _write_full_config_no_chats
    write(builtin_cfg, "full", ["probes"])

    with (
        patch("chaoscypher_cli.benchmark.discovery.user_dataset_root", return_value=user_ds),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: load_config(
                name, builtin_root=builtin_cfg, user_root=user_cfg
            ),
        ),
        patch("chaoscypher_cli.commands.benchmark.run.run_benchmark") as extraction_run,
        patch("chaoscypher_cli.benchmark.orchestrator.run_full_benchmark") as full_run,
    ):
        result = CliRunner().invoke(run, ["full", "--out", str(tmp_path / "out")])

    assert isinstance(result.exception, SystemExit) and result.exit_code == 1, result.output
    reason = "only kind='extraction'" if pack == "user" else "no dataset bundle with id 'probes'"
    assert reason in " ".join(result.output.split())
    extraction_run.assert_not_called()
    full_run.assert_not_called()


def test_estimate_names_the_probes(tmp_path: Path):
    result = CliRunner().invoke(run, ["probes", "--estimate", "--out", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    assert "Datasets: 1" in result.output
    assert re.search(r"probes: \d+ extractors x \d+ probes", result.output)


def test_estimate_counts_every_dataset_in_every_stage(capsys: pytest.CaptureFixture[str]):
    """Stage 2 announced one dataset's entity embeds however many the config names."""
    model = object()
    cfg = SimpleNamespace(
        extractors=[model] * 2,
        embedders=[model] * 3,
        chats=[model],
        judge=None,
        retrieval_pins=None,
    )
    asked = SimpleNamespace(
        queries=[SimpleNamespace(band="single_hop"), SimpleNamespace(band="out_of_scope")]
    )
    bundles = [SimpleNamespace(queries=asked)] * 4
    _print_estimate(cfg, bundles, [])

    printed = capsys.readouterr().out
    assert "Stage 1 (extraction): 8 extraction runs" in printed
    assert "6 (extractor, embedder) pairs x (~600 entity embeds + 4 query embeds)" in printed
    assert "over 4 datasets = 48 chat completions + 0 judge calls" in printed

    cfg.judge, cfg.retrieval_pins = model, "pins"
    _print_estimate(cfg, bundles, [])
    printed = capsys.readouterr().out
    assert "48 chat completions + 96 judge calls" in printed  # two questions per answer
    assert "Stage 2" not in printed  # a pinned run embeds nothing


def test_local_only_drops_commercial_models_before_the_estimate_and_the_run():
    """The estimate counted the models --local-only was about to drop."""
    from chaoscypher_cli.benchmark.config import BenchmarkConfig
    from chaoscypher_cli.benchmark.models import ModelConfig
    from chaoscypher_cli.commands.benchmark.run import _local_models_only

    local = ModelConfig(provider="ollama", model="a", label="A")
    cloud = ModelConfig(provider="openai", model="b", label="B")
    cfg = BenchmarkConfig(
        name="full",
        description="",
        seed=42,
        temperature=0.0,
        dataset_ids=["demo"],
        extractors=[local, cloud],
        embedders=[local],
        chats=[cloud],
        judge=cloud,
        config_name="full",
        source="builtin",
    )
    kept = _local_models_only(cfg)
    assert (kept.extractors, kept.embedders, kept.chats, kept.judge) == (
        [local],
        [local],
        None,
        None,
    )


def test_run_refuses_graph_flags_on_an_extractors_only_config(tmp_path: Path):
    """2026-10-19 audit: --reuse-graph / --rebuild-graphs were parsed and silently ignored here."""
    builtin_ds, user_ds, builtin_cfg, user_cfg = _patch_roots(tmp_path)
    _write_dataset(builtin_ds, "p1")
    _write_config(builtin_cfg, "extraction", ["p1"])
    out_dir = tmp_path / "out"

    with (
        patch("chaoscypher_cli.commands.benchmark.run.run_benchmark", return_value=[]) as mock_run,
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_dataset_bundle",
            side_effect=_make_load_bundle_side_effect(builtin_ds, user_ds),
        ),
        patch(
            "chaoscypher_cli.commands.benchmark.run.load_config",
            side_effect=lambda name: __import__(
                "chaoscypher_cli.benchmark.config", fromlist=["load_config"]
            ).load_config(name, builtin_root=builtin_cfg, user_root=user_cfg),
        ),
        patch("chaoscypher_cli.benchmark.models.assert_registry_coverage", return_value=[]),
    ):
        runner = CliRunner()
        result = runner.invoke(run, ["extraction", "--reuse-graph", "--out", str(out_dir)])

    assert result.exit_code != 0
    assert "apply to a full config" in result.output
    mock_run.assert_not_called()
