# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Doctor command - Comprehensive system diagnostics.

Superset of ``chaoscypher health``: same Ollama / model / search / DB
probes, plus Lexicon hub reachability, local Cortex API reachability,
settings.yaml presence + parse status, and stale-file detection.

``health`` stays as the fast, scripted-friendly subset. ``doctor``
is the full pre-launch sweep an operator runs when something is
"off" but they don't yet know what.

Example:
    chaoscypher doctor
"""

from __future__ import annotations

import sys
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import click
from rich.console import Console
from rich.markup import escape

from chaoscypher_cli import engine_config
from chaoscypher_cli.commands.health import (
    FAIL,
    OK,
    WARN,
    check_ollama,
    connect_context_stats,
    print_llm_checks,
)
from chaoscypher_cli.utils.paths import get_config_dir
from chaoscypher_core.app_config import get_settings, reload_settings
from chaoscypher_core.app_config.stop_window import stop_window_warnings
from chaoscypher_core.utils.checked_http import checked_sync_client
from chaoscypher_core.utils.first_use import load_own_modules
from chaoscypher_core.utils.url_safety import LEXICON_URL_SETTING, why_not_allowed


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings


console = Console()


def check_lexicon_hub(base_url: str, timeout: float) -> tuple[bool, str | None]:
    """Probe the Lexicon hub root.

    Returns:
        (reachable, short detail message). Detail is ``None`` on
        success and a short human string on failure.
    """
    try:
        with checked_sync_client(
            LEXICON_URL_SETTING, timeout=timeout, follow_redirects=True
        ) as client:
            status = client.head(base_url).status_code
        # We're not validating the hub's API shape, only that something HTTP is
        # responding. 4xx/5xx still proves the host is reachable; treat as a
        # warn, not a hard fail. (E.g., a hub deploy returning 404 on HEAD / is
        # still a connectable hub.)
        return True, None if status < 400 else f"HTTP {status}"
    except Exception as exc:
        return False, why_not_allowed(base_url, LEXICON_URL_SETTING) or type(exc).__name__


def check_cortex(candidate_urls: list[str], timeout: float) -> tuple[bool, str | None]:
    """Probe candidate local Cortex API endpoints.

    The CLI works standalone without Cortex, so failure is informational.

    Args:
        candidate_urls: Base URLs to try (e.g. ``http://127.0.0.1:8081``).
        timeout: Per-attempt timeout in seconds.

    Returns:
        (reachable, base_url_that_responded). ``base_url`` is ``None`` if
        no candidate responded.
    """
    for base in candidate_urls:
        url = f"{base.rstrip('/')}/api/v1/health"
        try:
            req = urllib.request.Request(url, method="GET")  # noqa: S310
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                if 200 <= resp.status < 500:
                    return True, base
        except Exception:  # noqa: S112 — probing candidates; the next URL is the recovery
            continue
    return False, None


def check_config_file() -> tuple[bool, str, str | None]:
    """Check the unified settings.yaml file.

    Engine + client config all live in ``<data_dir>/settings.yaml`` as of the
    2026-06 config unification (cli.yaml was retired).

    Returns:
        (exists, path_as_str, parse_error_or_none). ``parse_error`` is
        ``None`` when the file is absent (which is not an error — the
        CLI ships sensible defaults) or when it parsed cleanly.
    """
    path = engine_config.settings_yaml_path()
    if not path.exists():
        return False, str(path), None

    # Re-load engine settings to surface any parse/validation error.
    # ``get_settings()`` itself falls back to defaults on YAML errors; we want
    # a structured signal here.
    try:
        reload_settings()
    except Exception as exc:
        return True, str(path), str(exc)
    return True, str(path), None


def check_stale_config_files() -> list[str]:
    """Report leftover, no-longer-read files in the config directory.

    The 2026-06 config unification retired ``cli.yaml`` (settings moved to
    settings.yaml) and ``credentials.json`` (an old lexicon login). A pure
    existence check — deliberately no imports of the lexicon subsystem — so an
    old file is flagged as safe to delete.

    Returns:
        A list of human-readable notices, one per stale file found.
    """
    try:
        config_dir = get_config_dir()
    except Exception:
        return []
    return [
        f"{config_dir / stale} (stale, ignored — safe to delete)"
        for stale in ("cli.yaml", "credentials.json")
        if (config_dir / stale).exists()
    ]


def check_domain_packs(settings: Settings) -> list[str]:
    """Name every domain pack file that was refused, and what a pack sets that is ignored.

    Returns:
        One line per finding, refused packs first; empty when every pack is
        loaded and read whole.
    """
    from chaoscypher_core.app_config.engine_factory import build_engine_settings
    from chaoscypher_core.services.sources.engine.extraction.domains import get_domain_registry

    try:
        registry = get_domain_registry(
            build_engine_settings(settings), database_name=settings.current_database
        )
    except Exception as exc:
        return [f"The packs could not be read: {type(exc).__name__}: {exc}"]
    return [
        *(f"{name!r} refused: {why}" for name, why in sorted(registry.load_errors().items())),
        *(
            f"{name!r}: {line}"
            for name, lines in sorted(registry.load_warnings().items())
            for line in lines
        ),
    ]


@click.command()
def doctor() -> None:
    """Comprehensive system diagnostics for Chaos Cypher.

    Runs every probe ``health`` runs, plus Lexicon hub reachability,
    local Cortex API reachability, CLI config file presence, and domain
    packs that did not load.

    Use ``chaoscypher health`` for the faster scripted-friendly subset.

    Example:
        chaoscypher doctor
    """
    settings = get_settings()
    issues = 0

    console.print()
    console.print("  [bold]Chaos Cypher System Diagnostics[/bold]")
    console.print("  " + "-" * 35)

    # Engine config (LLM, embedding, lexicon) reads from settings.yaml as of
    # the 2026-06 config unification; cli.yaml no longer carries these.
    embedding_model_name = settings.embedding.model
    lexicon_url = settings.lexicon.url

    # Cortex candidates, read from the same settings the launchers use:
    # `chaoscypher serve` binds `cli.api_port`, `cc-cortex start` and the
    # Docker dev stack `ports.web_ui_api`. Either is a valid "local Cortex"
    # — we just want to know if anything is listening.
    cortex_candidates = list(
        dict.fromkeys(
            f"http://127.0.0.1:{port}"
            for port in (settings.cli.api_port, settings.ports.web_ui_api)
        )
    )
    cortex_timeout = settings.cli.ollama_connect_timeout_seconds

    load_own_modules()  # the checks run in threads
    pool = ThreadPoolExecutor(max_workers=settings.cli.health_check_workers)
    ollama_future = (
        pool.submit(check_ollama, settings.llm.primary_ollama_url)
        if settings.llm.chat_provider == "ollama"
        else None
    )
    db_future: Future[dict[str, Any]] = pool.submit(connect_context_stats)
    hub_future: Future[tuple[bool, str | None]] = pool.submit(
        check_lexicon_hub, lexicon_url, cortex_timeout
    )
    cortex_future: Future[tuple[bool, str | None]] = pool.submit(
        check_cortex, cortex_candidates, cortex_timeout
    )

    # 1-3. The chat provider and its models
    issues += print_llm_checks(settings, ollama_future.result() if ollama_future else None, console)

    # 4. Embeddings
    short_name = (
        embedding_model_name.rsplit("/", maxsplit=1)[-1]
        if "/" in embedding_model_name
        else embedding_model_name
    )
    console.print(f"  {OK} Embeddings      {short_name} configured")

    # 5-6. Search index + database
    db_result = db_future.result()

    if db_result.get("context_error"):
        console.print(f"  {WARN} Search Index    Skipped (no database configured)")
        console.print(f"  {WARN} Database        Skipped (no database configured)")
    else:
        if "search_error" in db_result:
            console.print(f"  {FAIL} Search Index    Check failed")
            issues += 1
        elif "search_stats" in db_result:
            stats = db_result["search_stats"]
            fulltext = stats.get("fulltext", {}).get("document_count", 0)
            vectors = stats.get("vector", {}).get("vector_count", 0)
            if fulltext == 0 and vectors == 0:
                console.print(f"  {WARN} Search Index    Empty (no indexed content)")
            else:
                console.print(f"  {OK} Search Index    {fulltext:,} docs / {vectors:,} vectors")
        else:
            console.print(f"  {WARN} Search Index    Not available")

        if "db_error" in db_result:
            console.print(f"  {FAIL} Database        Check failed")
            issues += 1
        elif "node_count" in db_result:
            nodes = db_result["node_count"]
            edges = db_result["edge_count"]
            if nodes == 0:
                console.print(f"  {WARN} Database        Empty (0 entities)")
            else:
                console.print(
                    f"  {OK} Database        {nodes:,} entities / {edges:,} relationships"
                )
        else:
            console.print(f"  {WARN} Database        Not available")

    # 7. Lexicon hub
    hub_reachable, hub_detail = hub_future.result()
    if hub_reachable:
        suffix = f" ({hub_detail})" if hub_detail else ""
        console.print(f"  {OK} Lexicon Hub     {lexicon_url}{suffix}")
    else:
        # The CLI works without the hub; treat as a warning rather than
        # an outright failure so `chaoscypher doctor` doesn't go red on
        # an air-gapped box.
        console.print(
            f"  {WARN} Lexicon Hub     Not reachable ({lexicon_url}) — pulls/pushes will fail"
        )

    # 8. Cortex (local)
    cortex_reachable, cortex_base = cortex_future.result()
    if cortex_reachable:
        console.print(f"  {OK} Cortex API      Running at {cortex_base}")
    else:
        # Standalone CLI users don't need Cortex; informational only.
        console.print(
            f"  {WARN} Cortex API      Not running locally — start with `chaoscypher serve`"
        )

    # 9. Config file
    cfg_exists, cfg_path, cfg_error = check_config_file()
    if cfg_error is not None:
        console.print(f"  {FAIL} Config File     {cfg_path}: {cfg_error}")
        issues += 1
    elif cfg_exists:
        console.print(f"  {OK} Config File     {cfg_path}")
    else:
        console.print(f"  {WARN} Config File     {cfg_path} (not created — running with defaults)")

    # 9b. Stale, no-longer-read files left behind by the config unification.
    for notice in check_stale_config_files():
        console.print(f"  {WARN} Stale File      {notice}")

    # 9c. Shutdown times against Docker's stop window (shown only when they do not fit)
    for stop_warning in stop_window_warnings(settings.shutdown):
        console.print(f"  {WARN} Stop Window     {stop_warning}")

    # 9d. Domain packs that did not load, or set something nothing reads
    for notice in check_domain_packs(settings):
        console.print(f"  {WARN} Domain Pack     {escape(notice)}", soft_wrap=True)

    pool.shutdown(wait=False)

    console.print()
    if issues == 0:
        console.print("  [green]All systems healthy.[/green]")
    else:
        console.print(f"  [red]{issues} issue{'s' if issues != 1 else ''} found.[/red]")
    console.print()

    if issues > 0:
        sys.exit(1)
