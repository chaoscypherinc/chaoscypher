# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Package load command - Import a .ccx package file.

Imports a CCX (Chaos Cypher eXchange) package file into the
knowledge graph, including templates, nodes, edges and sources (a
package's workflow trigger rows are skipped with a warning).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from rich.console import Console
from rich.markup import escape
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import print_caught_error


if TYPE_CHECKING:
    from chaoscypher_core.services.package.importer.models import ImportStats

console = Console()


def _resolve_package(_ctx: click.Context, _param: click.Parameter, value: str) -> str:
    """The package file: a path, or the file name of a pulled package."""
    from chaoscypher_cli.utils.packages import find_package_file

    found = find_package_file(value)
    if found is None:
        msg = f"Path {value!r} does not exist, and no pulled package has that file name."
        raise click.BadParameter(msg)
    return str(found)


@click.command("load")
@click.argument("package", type=click.Path(), callback=_resolve_package)
@click.option(
    "--merge/--replace",
    default=False,
    help="Reuse local templates when a CCX template shares the same name. "
    "Default is --replace: every import creates fresh, fully self-contained templates.",
)
@click.option("--templates/--no-templates", default=True, help="Import templates (default: yes)")
@click.option(
    "--knowledge/--no-knowledge",
    default=True,
    help="Import knowledge nodes and edges (default: yes)",
)
@click.option(
    "--workflows/--no-workflows",
    default=True,
    help=(
        "Read the package's workflow trigger rows; they are skipped with a warning, "
        "since workflows do not round-trip through CCX (default: yes)"
    ),
)
@click.option(
    "--sources/--no-sources",
    default=True,
    help="Import sources, chunks and citations (default: yes)",
)
@click.option("--database", "-d", default="default", help="Database name")
def load(
    package: str,
    merge: bool,
    templates: bool,
    knowledge: bool,
    workflows: bool,
    sources: bool,
    database: str,
) -> None:
    """Import a .ccx package file into the knowledge graph.

    Imports the selected content types from a CCX package. Each import is
    fully self-contained: every entity, including templates, is given a
    fresh ID. Pass --merge to reuse local templates that share a name with
    a template inside the package.

    PACKAGE is a path, or the file name of a package fetched with
    `chaoscypher pull`.

    \b
    Examples:
        chaoscypher graph package load my-knowledge.ccx
        chaoscypher graph package load export.ccx --no-templates
        chaoscypher graph package load backup.ccx --merge
        chaoscypher graph package load data.ccx -d my-project
    """  # noqa: D301  -- Click \x08 paragraph escape, intentional non-raw docstring.
    try:
        ctx = get_context(database_name=database)

        from chaoscypher_core.services.package.importer import CcxImporter, ImportOptions

        # Create the CCX 3.0 importer (upsert-by-IRI; re-import is idempotent).
        # The storage adapter is the sources port — the same object the worker
        # import path uses — so sources.jsonl (chunks + citations) lands and
        # a loaded package answers with its citations, like `mount` does.
        importer = CcxImporter(
            graph_repository=ctx.graph_repository,
            sources_repository=ctx.storage_adapter,
            workflow_db=None,  # CLI doesn't have workflow DB for triggers
        )

        # Build options
        options = ImportOptions(
            skip_existing_templates=merge,  # If merge, reuse local templates by name
            import_templates=templates,
            import_knowledge=knowledge,
            import_workflows=workflows,
            import_sources=sources,
            # Use resolved ctx.database_name (honours db switch / env / config)
            # rather than the raw Click default which stays "default".
            database_name=ctx.database_name,
        )

        archive_path = Path(package)

        console.print(f"[cyan]Importing:[/cyan] {escape(archive_path.name)}")
        if merge:
            console.print("[dim]Mode: Merge (reuse local templates by name)[/dim]")
        else:
            console.print("[dim]Mode: Replace (fresh templates, fully self-contained)[/dim]")

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            progress.add_task(f"Importing {archive_path.name}...", total=None)
            stats = asyncio.run(importer.import_from_path(archive_path, options))

        # Make the imported knowledge searchable (embed + index). The CLI has
        # no queue, so the two passes the worker enqueues run inline here.
        _index_imported(ctx, stats)

        # Display results
        _display_import_results(stats)

        if not stats.is_success:
            sys.exit(1)

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)


def _index_imported(ctx: Any, stats: ImportStats) -> None:
    """Embed + vector-index the imported sources and nodes so they are searchable.

    Runs the same two passes the worker enqueues after a hub import
    (``index_imported_package``): every imported source (its nodes and its
    chunks), then the source-less remainder of the imported nodes. Best-effort:
    the import is still a success if the local embedding model is unavailable
    (everything stays keyword-searchable via FTS).
    """
    if not stats.imported_node_ids and not stats.imported_source_ids:
        return
    import asyncio

    from chaoscypher_core.operations.importing.imported_source_handler import (
        index_imported_package,
    )

    engine = getattr(ctx, "_engine", None)
    if engine is None:
        return
    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            progress.add_task("Indexing for search (local embedding model)...", total=None)
            counts = asyncio.run(
                index_imported_package(
                    imported_source_ids=stats.imported_source_ids,
                    imported_node_ids=stats.imported_node_ids,
                    storage_adapter=ctx.storage_adapter,
                    graph_repository=ctx.graph_repository,
                    indexing_service=engine.indexing_service,
                    search_repository=ctx.search_repository,
                    database_name=ctx.database_name,
                )
            )
        console.print(
            f"[green]✓ Indexed {counts['sources_indexed']} sources and "
            f"{len(stats.imported_node_ids)} nodes for search[/green]"
        )
    except Exception as e:
        print_caught_error(e, label="⚠ Search indexing skipped", style="yellow", console=console)


def _display_import_results(stats: ImportStats) -> None:
    """Display import statistics.

    Args:
        stats: Import statistics from the service.
    """
    table = Table(title="Import Results")
    table.add_column("Category", style="cyan")
    table.add_column("Count", justify="right")

    table.add_row("Templates imported", str(stats.templates_imported))
    table.add_row("Templates skipped", str(stats.templates_skipped))
    table.add_row("Nodes imported", str(stats.nodes_imported))
    table.add_row("Edges imported", str(stats.edges_imported))
    table.add_row("Workflows imported", str(stats.workflows_imported))
    table.add_row("Workflow edges imported", str(stats.workflow_edges_imported))
    table.add_row("Sources imported", str(stats.sources_imported))
    table.add_row("Chunks imported", str(stats.chunks_imported))
    table.add_row("Citations imported", str(stats.citations_imported))
    # A bundle from before the core entity types: what moved onto them.
    for old_type, row in stats.core_types_mapped.items():
        table.add_row(f"Mapped {escape(old_type)} -> {row['core_type']}", str(row["count"]))

    console.print(table)

    if stats.checksum_verified:
        console.print("[green]✓ Checksums verified[/green]")

    if stats.warnings:
        console.print("\n[yellow]Warnings:[/yellow]")
        for warning in stats.warnings:
            console.print(f"  • {escape(warning)}")

    if stats.errors:
        console.print("\n[red]Errors:[/red]")
        for error in stats.errors:
            console.print(f"  • {escape(error)}")

    if stats.is_success:
        console.print(f"\n[green]✓ Imported {stats.total_items} items[/green]")
    else:
        console.print("\n[red]✗ Import failed with errors[/red]")
