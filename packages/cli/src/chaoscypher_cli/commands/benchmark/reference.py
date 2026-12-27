# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""`chaoscypher benchmark reference` - export and list grounded-chat reference packs.

A reference pack is the fixed graph a grounded-chat run retrieves from,
exported from a local run's graph cache so an MCP client's model (through
``start_benchmark`` with ``suite: chat``) answers from exactly the graph the
local chat models did. See :mod:`chaoscypher_core.benchmark.reference`.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import click
from rich.console import Console
from rich.table import Table

from chaoscypher_cli.benchmark.config import DEFAULT_SEED, DEFAULT_TEMPERATURE


if TYPE_CHECKING:
    from chaoscypher_core.benchmark.reference import ReferencePack


def _default_data_dir() -> Path:
    """The configured data directory (where the MCP server looks for packs)."""
    from chaoscypher_core.app_config import get_settings

    return Path(get_settings().paths.data_dir)


def _extractor_label(model_id: str) -> str:
    """The registry's display name for ``model_id``, or the id itself."""
    from chaoscypher_cli.benchmark.models_registry import load_registry

    entry = load_registry().get(model_id)
    return entry.label.replace(" (local)", "") if entry else model_id


async def _build_index(pack: ReferencePack) -> None:
    """Open the pack's indexed engine once, so the first MCP task does not have to."""
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.app_config.engine_factory import build_engine_settings

    async with pack.indexed_engine(build_engine_settings(get_settings())):
        pass


def _export_llm_store(
    root: Path, provider: str, model: str, *, model_build: str | None, console: Console
) -> dict[str, str]:
    """Write the extractor's completions from the run's completion store into the pack.

    The run's store is the one ``benchmark run`` recorded into (the configured
    ``cache`` section's ``completions.db``); only the entries of the
    extractor's model build are taken (``--model-build``, else the one build
    of ``provider``/``model`` the store holds). Returns the manifest fields
    (:data:`~chaoscypher_core.benchmark.reference.LLM_STORE_FIELDS`), empty when
    the store holds nothing of the extractor (the pack ships no store).

    With them goes the batch size the answers are keyed on, for an extractor that takes
    one: the one set now, as the store does not say it. After a change of
    ``llm.ollama_num_batch`` export with the run's; a wrong one ends a replay at a miss.

    Raises:
        click.ClickException: When ``--model-build`` is not in the store, or the
            store holds several builds of the extractor and none was chosen.
    """
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.app_config.engine_factory import build_engine_settings
    from chaoscypher_core.benchmark.reference import LLM_STORE_FILE, LLM_STORE_NUM_BATCH_FIELD
    from chaoscypher_core.cache import wiring
    from chaoscypher_core.cache.chat import COMPLETIONS_NAMESPACE, NUM_BATCH_CONFIG_KEYS
    from chaoscypher_core.cache.export import export_store
    from chaoscypher_core.cache.keys import build_names_model
    from chaoscypher_core.cache.sqlite_store import read_entries

    settings = build_engine_settings(get_settings())
    source = wiring.store_path(settings, "completions")
    builds = (
        sorted(
            {
                entry.model_build
                for _ns, _key, entry in read_entries(source, namespace=COMPLETIONS_NAMESPACE)
                if build_names_model(entry.model_build, provider, model)
            }
        )
        if source.is_file()
        else []
    )
    if model_build is not None and model_build not in builds:
        msg = (
            f"--model-build {model_build!r} has no completions in {source} "
            f"(builds of {provider}/{model} there: {', '.join(builds) or 'none'})"
        )
        raise click.ClickException(msg)
    if model_build is None and len(builds) > 1:
        msg = (
            f"{source} holds {len(builds)} builds of {provider}/{model} "
            f"({', '.join(builds)}); pass --model-build with the one that built the graph"
        )
        raise click.ClickException(msg)
    build = model_build or (builds[0] if builds else None)
    if build is None:
        console.print(
            f"[yellow]No completions of {provider}/{model} in {source}:[/yellow] "
            "the pack ships no LLM store (record one by running the benchmark with the "
            "completion cache on)."
        )
        return {}
    sha = export_store(
        wiring.open_store(settings, "completions"),
        root / LLM_STORE_FILE,
        namespace=COMPLETIONS_NAMESPACE,
        model_build=build,
    )
    console.print(f"LLM store: the completions of {build} ({LLM_STORE_FILE})")
    fields = {"llm_store": LLM_STORE_FILE, "llm_store_sha256": sha, "model_build": build}
    if num_batch_key := NUM_BATCH_CONFIG_KEYS.get(provider):
        fields[LLM_STORE_NUM_BATCH_FIELD] = str(getattr(settings.llm, num_batch_key))
    return fields


@click.group("reference")
def reference_group() -> None:
    """Export and list the reference graphs grounded-chat MCP runs retrieve from."""


@reference_group.command("export")
@click.option(
    "--workspace",
    type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help=(
        "Benchmark workspace holding graph_cache/ (default: the one `benchmark run` "
        "and install.py use, graph_cache.default_workspace())."
    ),
)
@click.option(
    "--dataset", "dataset_id", required=True, help="Dataset id, e.g. war_and_peace_book1."
)
@click.option(
    "--extractor",
    required=True,
    help="provider/model that built the graph, e.g. ollama/gemma4:31b.",
)
@click.option(
    "--embedder",
    required=True,
    help="provider/model the local chat rows retrieved with, e.g. ollama/qwen3-embedding:0.6b.",
)
@click.option(
    "--dedup-embedder",
    required=True,
    help=(
        "provider/model whose vectors merged the graph's entities at extraction "
        "(`benchmark run` prints it), or 'exact' when semantic dedup was off; "
        "part of the graph's cache key."
    ),
)
@click.option("--name", default=None, help="Pack name (default: the dataset id).")
@click.option(
    "--data-dir",
    type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Data directory to write the pack under (default: the configured one).",
)
@click.option("--force", is_flag=True, help="Replace an existing pack of the same name.")
@click.option(
    "--index/--no-index",
    default=True,
    show_default=True,
    help="Re-embed the pack with its embedder now (needs the embedder running).",
)
@click.option(
    "--seed",
    type=int,
    default=DEFAULT_SEED,
    show_default=True,
    help="Decoding seed the cached graph was extracted with (part of its cache key).",
)
@click.option(
    "--temperature",
    type=float,
    default=DEFAULT_TEMPERATURE,
    show_default=True,
    help="Decoding temperature the cached graph was extracted with (part of its cache key).",
)
@click.option(
    "--llm-store/--no-llm-store",
    default=True,
    show_default=True,
    help=(
        "Ship the extractor's completions from the run's completion store (llm_store.db), so "
        "`benchmark run --replay` rebuilds the graph with no model calls."
    ),
)
@click.option(
    "--model-build",
    default=None,
    help=(
        "The extractor's build id to export (provider:model:digest@server) when the store "
        "holds more than one."
    ),
)
def export_cmd(
    workspace: Path | None,
    dataset_id: str,
    extractor: str,
    embedder: str,
    dedup_embedder: str,
    name: str | None,
    data_dir: Path | None,
    force: bool,
    index: bool,
    seed: int,
    temperature: float,
    llm_store: bool,
    model_build: str | None,
) -> None:
    """Export a cached reference graph and its chat fixture as a reference pack."""
    from chaoscypher_cli.benchmark.discovery import load_dataset_bundle
    from chaoscypher_cli.benchmark.graph_cache import (
        GraphCache,
        dataset_corpus_identity,
        default_workspace,
        resolution_for,
    )
    from chaoscypher_cli.benchmark.models import ModelConfig
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.benchmark.reference import (
        PACK_NAME_RE,
        ReferencePackError,
        load_pack,
        reference_root,
        split_model_id,
        write_manifest,
    )
    from chaoscypher_core.benchmark.snapshot import snapshot_sqlite

    console = Console()
    pack_name = name or dataset_id
    if not PACK_NAME_RE.match(pack_name):
        msg = f"{pack_name!r} is not a valid pack name"
        raise click.BadParameter(msg, param_hint="--name")
    try:
        ext_provider, ext_model = split_model_id(extractor)
        split_model_id(embedder)
        if dedup_embedder != "exact":
            split_model_id(dedup_embedder)
    except ReferencePackError as exc:
        raise click.BadParameter(str(exc)) from exc
    try:
        bundle = load_dataset_bundle(dataset_id)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    if bundle.queries_path is None:
        msg = f"dataset {dataset_id!r} has no chat fixture (queries_path)"
        raise click.ClickException(msg)

    workspace = workspace or default_workspace()
    resolution = resolution_for(get_settings())
    cache = GraphCache(
        root=workspace / "graph_cache", dedup_embedder=dedup_embedder, resolution=resolution
    )
    model = ModelConfig(provider=ext_provider, model=ext_model, label=extractor)
    key = cache.key_for(
        corpus_id=bundle.id,
        corpus_version=bundle.version,
        extractor=model,
        seed=seed,
        temperature=temperature,
    )
    snapshot = workspace / "graph_cache" / key / "app.db"
    if not snapshot.is_file():
        msg = (
            f"no cached graph for {dataset_id} {bundle.version} by {extractor} "
            f"at seed {seed} / temperature {temperature}, entities merged with "
            f"{dedup_embedder} (looked for {snapshot}); "
            "run the chat benchmark with that extractor and those pins first"
        )
        raise click.ClickException(msg)
    adopted = cache.slot_adopted_from(key)
    if adopted is not None:
        # audit wave 3: the slot holds pack <adopted>'s graph under today's key; exported, it
        # would become a "new" pack that claims today's extraction recipe for an older graph
        msg = (
            f"the cached graph at {snapshot} was seeded from pack {adopted!r} by "
            "install.py --adopt-current-recipe, not extracted here; it is not exported as a "
            f"new pack. Use {adopted!r} as it is, or extract the graph (benchmark run without "
            "REUSE_GRAPH replaces the adopted slot) and export that"
        )
        raise click.ClickException(msg)

    base = data_dir or _default_data_dir()
    final = reference_root(base) / pack_name
    if final.exists() and not force:
        msg = f"pack {pack_name!r} exists at {final}; pass --force"
        raise click.ClickException(msg)
    # Built under a sibling of the reference root (the manifest's name must
    # match its directory, and a building pack must not be listed) and swapped
    # in whole: ``--force`` used to delete the old pack first, so a build that
    # failed (or a Ctrl+C) left no pack at all, or a half-written one
    # (2026-10-19 audit).
    root = final.parent.with_name(f"{final.parent.name}.building") / pack_name
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    try:
        snapshot_sqlite(snapshot, root / "app.db")
        shutil.copyfile(bundle.queries_path, root / "queries.yaml")
        store_fields = (
            _export_llm_store(
                root, ext_provider, ext_model, model_build=model_build, console=console
            )
            if llm_store
            else {}
        )
        write_manifest(
            root,
            {
                "name": pack_name,
                "fixture_id": bundle.id,
                "fixture_version": bundle.version,
                "corpus_id": bundle.id,
                "extractor": extractor,
                "extractor_label": _extractor_label(extractor),
                "embedder": embedder,
                "dedup_embedder": dedup_embedder,
                "graph_cache_key": key,
                "created": datetime.now(tz=UTC).isoformat(timespec="seconds"),
                **({"resolution": resolution} if resolution else {}),
                # The domain and corpus the graph cache keys on (audit W2-4): install.py
                # seeds the slot the sweep computes only when the manifest records them.
                **{
                    k: v
                    for k, v in zip(
                        ("extraction_domain", "corpus_sha256"),
                        dataset_corpus_identity(bundle.id),
                        strict=True,
                    )
                    if v
                },
                # The recipe the key proves, recorded so install.py seeds the same slot
                # the corpus's domain's recipe, as the slot's key (audit wave 4, M3)
                "extraction_recipe": cache.recipe_for(bundle.id),
                "snapshot_file": "app.db",
                "queries_file": "queries.yaml",
                # the completions the graph was built from (replay: no model calls)
                **store_fields,
            },
        )
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise
    if final.exists():
        shutil.rmtree(final)
    final.parent.mkdir(parents=True, exist_ok=True)
    building_root = root.parent
    root.replace(final)
    root = final
    with contextlib.suppress(OSError):
        building_root.rmdir()  # only when nothing else is building
    pack = load_pack(base, pack_name)
    console.print(f"[green]Wrote reference pack[/green] {pack_name} to {root}")
    if index:
        console.print(f"Indexing with {embedder} ...")
        asyncio.run(_build_index(pack))
        console.print("[green]Indexed.[/green]")
    else:
        console.print("Not indexed: the first grounded-chat task indexes it.")


@reference_group.command("list")
@click.option(
    "--data-dir",
    type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Data directory to look under (default: the configured one).",
)
def list_cmd(data_dir: Path | None) -> None:
    """List the reference packs a grounded-chat MCP run can use."""
    from chaoscypher_core.benchmark.reference import list_packs, reference_root

    console = Console()
    root = data_dir or _default_data_dir()
    packs = list_packs(root)
    if not packs:
        console.print(
            f"[yellow]No reference packs under {reference_root(root)}.[/yellow] "
            "Create one with `chaoscypher benchmark reference export`."
        )
        return
    table = Table(title=f"Reference packs ({reference_root(root)})")
    for column in ("Name", "Fixture", "Extractor", "Embedder", "Created", "Indexed"):
        table.add_column(column, overflow="fold")
    for pack in packs:
        table.add_row(
            pack.name,
            f"{pack.fixture_id} {pack.fixture_version}",
            pack.extractor,
            pack.embedder,
            pack.created,
            "yes" if pack.index_is_ready() else "no",
        )
    console.print(table)


__all__ = ["reference_group"]
