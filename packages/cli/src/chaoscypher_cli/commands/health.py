# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Health command - Check system health status.

Checks the chat provider (Ollama, or a cloud provider's key), its models,
embeddings, search index, and database status.

Example:
    chaoscypher health
"""

import asyncio
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

import click
from rich.console import Console
from rich.markup import escape

from chaoscypher_core.app_config import get_settings
from chaoscypher_core.app_config.stop_window import stop_window_warnings
from chaoscypher_core.utils.checked_http import checked_sync_client
from chaoscypher_core.utils.first_use import load_own_modules
from chaoscypher_core.utils.ollama_auth import ollama_auth
from chaoscypher_core.utils.url_safety import OLLAMA_URL_SETTING, why_not_allowed


console = Console()

# ASCII-safe status indicators (Unicode ✓/✗ fail on Windows cp1252 consoles).
# Re-exported here (and from `doctor.py`) so other diagnostic commands can
# render with the same vocabulary.
OK = "[green]+[/green]"
FAIL = "[red]x[/red]"
WARN = "[yellow]![/yellow]"

# Backwards-compatible aliases — referenced by tests and any out-of-tree code
# that imported the underscore-prefixed names before the doctor refactor.
_OK = OK
_FAIL = FAIL
_WARN = WARN

# A cloud chat provider's name and the setting that holds its key.
_CLOUD_PROVIDERS = {
    "openai": ("OpenAI", "llm.openai_api_key"),
    "anthropic": ("Anthropic", "llm.anthropic_api_key"),
    "gemini": ("Gemini", "llm.gemini_api_key"),
}


def check_ollama(base_url: str) -> tuple[bool, str | None, list[str]]:
    """Check Ollama connectivity and list installed models.

    Uses a single /api/tags call to prove connectivity and get models.

    Args:
        base_url: Ollama base URL.

    Returns:
        Tuple of (reachable, version, installed_model_names).
    """
    # Single call: /api/tags proves connectivity AND gives models
    try:
        settings = get_settings()
        with checked_sync_client(
            OLLAMA_URL_SETTING,
            timeout=settings.cli.ollama_connect_timeout_seconds,
            auth=ollama_auth(settings.llm),
            follow_redirects=True,
        ) as client:
            answer = client.get(f"{base_url}/api/tags").raise_for_status()
        models = [m.get("name", "unknown") for m in answer.json().get("models", [])]
    except Exception:
        return False, None, []

    return True, None, models


def print_llm_checks(
    settings: Any, ollama: tuple[bool, str | None, list[str]] | None, console: Console
) -> int:
    """Print the chat provider's rows (provider, chat model, extraction model).

    Args:
        settings: The app settings.
        ollama: What :func:`check_ollama` answered; None when the chat provider is a
            cloud one, whose key is checked for presence and form, with no network call.
        console: Where to print.

    Returns:
        How many of the rows are a problem.
    """
    llm = settings.llm
    if ollama is None:
        return _print_cloud_checks(settings, console)
    issues = 0
    reachable, _version, installed = ollama
    if reachable:
        console.print(f"  {OK} Ollama          Connected at {llm.primary_ollama_url}")
    else:
        reason = why_not_allowed(llm.primary_ollama_url, OLLAMA_URL_SETTING)
        problem = reason or f"Not reachable ({llm.primary_ollama_url})"
        console.print(f"  {FAIL} Ollama          {problem}")
        issues += 1
    chat_model = llm.ollama_chat_model
    for label, model in (
        ("Chat Model", chat_model),
        ("Extraction", llm.ollama_extraction_model or chat_model),
    ):
        if not model:
            console.print(f"  {WARN} {label:<15} Not configured (using chat model)")
        elif reachable and model in installed:
            console.print(f"  {OK} {label:<15} {model}")
        else:
            why = "NOT INSTALLED" if reachable else "(Ollama unreachable)"
            console.print(f"  {FAIL} {label:<15} {model} {why}")
            issues += 1
    return issues


def _print_cloud_checks(settings: Any, console: Console) -> int:
    """A cloud chat provider's rows: its key, then its models; the number of problems."""
    from chaoscypher_core.services.llm.health import get_llm_health

    provider = settings.llm.chat_provider
    if provider not in _CLOUD_PROVIDERS:
        console.print(f"  {WARN} {escape(str(provider)):<15} Not checked (unknown provider)")
        return 0
    label, key_setting = _CLOUD_PROVIDERS[provider]
    key_ok = asyncio.run(get_llm_health(settings)).verified
    if key_ok:
        console.print(f"  {OK} {label:<15} API key set (not tested)")
    else:
        console.print(f"  {FAIL} {label:<15} No usable API key; set {key_setting}")
    chat_model = getattr(settings.llm, f"{provider}_chat_model", None)
    extraction_model = getattr(settings.llm, f"{provider}_extraction_model", None) or chat_model
    console.print(f"  {OK} {'Chat Model':<15} {chat_model}")
    console.print(f"  {OK} {'Extraction':<15} {extraction_model}")
    return 0 if key_ok else 1


def connect_context_stats() -> dict[str, Any]:
    """Initialize CLIContext and gather DB/search stats in a background thread.

    Returns:
        Dict with search_stats, node_count, edge_count, or error keys.
    """
    try:
        from chaoscypher_cli.context import CLIContext

        ctx = CLIContext()
        ctx.connect()

        result: dict[str, Any] = {}

        search_repo = getattr(ctx, "search_repository", None)
        if search_repo:
            try:
                result["search_stats"] = search_repo.get_index_stats()
            except Exception:
                result["search_error"] = True

        graph_repo = getattr(ctx, "graph_repository", None)
        if graph_repo:
            try:
                result["node_count"] = graph_repo.count_nodes()
                result["edge_count"] = graph_repo.count_edges()
            except Exception:
                result["db_error"] = True

        return result

    except Exception:
        return {"context_error": True}


@click.command()
def health() -> None:
    """Check system health status.

    Checks the chat provider, its models, embeddings, search index, and database.

    Example:
        chaoscypher health
    """
    settings = get_settings()
    issues = 0

    console.print()
    console.print("  [bold]Chaos Cypher System Health[/bold]")
    console.print("  " + "-" * 35)

    # Engine config comes from settings.yaml, the single source of truth.
    embedding_model_name = settings.embedding.model

    # Ollama (when it is the chat provider) and the DB connect run in parallel.
    load_own_modules()  # the checks run in threads
    pool = ThreadPoolExecutor(max_workers=settings.cli.health_check_workers)
    ollama_future = (
        pool.submit(check_ollama, settings.llm.primary_ollama_url)
        if settings.llm.chat_provider == "ollama"
        else None
    )
    db_future: Future[dict[str, Any]] = pool.submit(connect_context_stats)

    # 1-3. The chat provider and its models (the DB connect continues in the background)
    issues += print_llm_checks(settings, ollama_future.result() if ollama_future else None, console)

    # 4. Embeddings
    short_name = (
        embedding_model_name.rsplit("/", maxsplit=1)[-1]
        if "/" in embedding_model_name
        else embedding_model_name
    )
    console.print(f"  {_OK} Embeddings      {short_name} configured")

    # 5-6. Search index and database (already running in background)
    db_result = db_future.result()

    if db_result.get("context_error"):
        console.print(f"  {_WARN} Search Index    Skipped (no database configured)")
        console.print(f"  {_WARN} Database        Skipped (no database configured)")
    else:
        # Search index
        if "search_error" in db_result:
            console.print(f"  {_FAIL} Search Index    Check failed")
            issues += 1
        elif "search_stats" in db_result:
            stats = db_result["search_stats"]
            fulltext = stats.get("fulltext", {}).get("document_count", 0)
            vectors = stats.get("vector", {}).get("vector_count", 0)
            if fulltext == 0 and vectors == 0:
                console.print(f"  {_WARN} Search Index    Empty (no indexed content)")
            else:
                console.print(f"  {_OK} Search Index    {fulltext:,} docs / {vectors:,} vectors")
        else:
            console.print(f"  {_WARN} Search Index    Not available")

        # Database
        if "db_error" in db_result:
            console.print(f"  {_FAIL} Database        Check failed")
            issues += 1
        elif "node_count" in db_result:
            nodes = db_result["node_count"]
            edges = db_result["edge_count"]
            if nodes == 0:
                console.print(f"  {_WARN} Database        Empty (0 entities)")
            else:
                console.print(
                    f"  {_OK} Database        {nodes:,} entities / {edges:,} relationships"
                )
        else:
            console.print(f"  {_WARN} Database        Not available")

    pool.shutdown(wait=False)

    # 7. Shutdown times against Docker's stop window (shown only when they do not fit)
    for stop_warning in stop_window_warnings(settings.shutdown):
        console.print(f"  {_WARN} Stop Window     {stop_warning}")

    # Summary
    console.print()
    if issues == 0:
        console.print("  [green]All systems healthy.[/green]")
    else:
        console.print(f"  [red]{issues} issue{'s' if issues != 1 else ''} found.[/red]")
    console.print()

    if issues > 0:
        sys.exit(1)
