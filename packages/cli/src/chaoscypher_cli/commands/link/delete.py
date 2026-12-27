# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Delete link command - Remove a link between nodes."""

import sys

import click
from rich.console import Console
from rich.markup import escape
from rich.prompt import Confirm

from chaoscypher_cli.commands.node._edges import list_connected_edges
from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import print_caught_error
from chaoscypher_cli.utils.templates import find_template
from chaoscypher_core.app_config import get_settings
from chaoscypher_core.exceptions import ValidationError


console = Console()


@click.command()
@click.argument("link_id", required=False)
@click.option("--source", "-s", help="Source node ID (used with --target)")
@click.option("--target", "-t", help="Target node ID (used with --source)")
@click.option(
    "--type", "link_type", help="Delete only links of this edge template: its ID or exact name"
)
@click.option("--force", "-f", is_flag=True, help="Skip confirmation prompt")
@click.option("--database", "-d", default="default", help="Database name")
def delete(
    link_id: str | None,
    source: str | None,
    target: str | None,
    link_type: str | None,
    force: bool,
    database: str,
) -> None:
    """Remove a link from the knowledge graph.

    Can delete by LINK_ID or by specifying --source and --target nodes.

    Example:
        chaoscypher graph link delete link-123
        chaoscypher graph link delete --source person-1 --target company-1
        chaoscypher graph link delete -s node-1 -t node-2 --type system_edge_works_at
    """
    try:
        ctx = get_context(database_name=database)
        # `is not None`: an empty value (an unset variable in a script) names
        # nothing, and must not delete more than a value would.
        if link_type is not None:
            link_type, _ = find_template(ctx.template_service, link_type, "edge")

        if link_id is not None:
            # Delete by link ID (raises NotFoundError if missing)
            edge = ctx.edge_service.get_edge(link_id)
            if link_type is not None and edge["template_id"] != link_type:
                msg = (
                    f"Link {link_id} is of type {edge['template_id']}, not {link_type}. "
                    "Nothing was deleted."
                )
                raise ValidationError(msg, field="type")

            console.print("[cyan]Link to delete:[/cyan]")
            console.print(f"  [dim]ID:[/dim] {escape(str(edge.get('id')))}")
            console.print(f"  [dim]Source:[/dim] {escape(str(edge.get('source_node_id')))}")
            console.print(f"  [dim]Target:[/dim] {escape(str(edge.get('target_node_id')))}")
            console.print(f"  [dim]Type:[/dim] {escape(str(edge.get('template_id')))}")

            if not force:
                if not Confirm.ask("\nAre you sure you want to delete this link?", default=False):
                    console.print("[yellow]Cancelled.[/yellow]")
                    return

            ctx.edge_service.delete_edge(link_id)
            console.print("[green]✓ Link deleted successfully![/green]")

        elif source and target:
            # Find links between source and target
            # Every page: a link past the first page was never found.
            edges = list_connected_edges(
                ctx.edge_service,
                node_id=source,
                page_size=get_settings().cli.edge_batch_size,
                edge_filter="source_node_id",
            )
            matching = [e for e in edges if e.get("target_node_id") == target]

            # Filter by type if specified
            if link_type is not None:
                matching = [e for e in matching if e.get("template_id") == link_type]

            if not matching:
                console.print(
                    f"[yellow]No links found from {escape(str(source))} to {escape(str(target))}[/yellow]"
                )
                if link_type is not None:
                    console.print(f"  [dim]Type filter:[/dim] {escape(str(link_type))}")
                return

            console.print(f"[cyan]Found {len(matching)} link(s) to delete:[/cyan]")
            for edge in matching:
                console.print(
                    f"  • {escape(str(edge.get('id')))} ({escape(str(edge.get('template_id')))})"
                )

            if not force:
                if not Confirm.ask(f"\nDelete {len(matching)} link(s)?", default=False):
                    console.print("[yellow]Cancelled.[/yellow]")
                    return

            deleted = 0
            for edge in matching:
                ctx.edge_service.delete_edge(edge["id"])
                deleted += 1

            console.print(f"[green]✓ Deleted {deleted} link(s)![/green]")

        else:
            console.print("[red]Error:[/red] Must provide LINK_ID or both --source and --target")
            sys.exit(1)

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
