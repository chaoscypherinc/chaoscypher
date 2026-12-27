# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Get command - Show link details."""

import json
import sys

import click
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import CommandConsole, print_caught_error, print_json, print_yaml


console = CommandConsole()


@click.command()
@click.argument("link_id")
@click.option(
    "--format",
    "-f",
    "output_format",
    default="table",
    type=click.Choice(["table", "json", "yaml"]),
    help="Output format",
)
@click.option("--database", "-d", default="default", help="Database name")
def get(link_id: str, output_format: str, database: str) -> None:
    """Show details of a specific link.

    LINK_ID is the unique identifier of the link.

    Example:
        chaoscypher graph link get edge-123
        chaoscypher graph link get edge-123 --format json
    """
    try:
        ctx = get_context(database_name=database)

        # Raises NotFoundError if missing
        link = ctx.edge_service.get_edge(link_id)

        if output_format == "json":
            print_json(json.dumps(link, indent=2, default=str))

        elif output_format == "yaml":
            print_yaml(link)

        else:  # table format
            # Display link details
            label = escape(link["label"])
            console.print(
                Panel(
                    f"[bold]{label}[/bold]\n[dim]ID: {escape(str(link_id))}[/dim]",
                    title="Link",
                    border_style="cyan",
                )
            )

            table = Table(show_header=False, box=None)
            table.add_column("Field", style="dim", width=20)
            table.add_column("Value", style="white")

            table.add_row("Source Node", link.get("source_node_id", ""))
            table.add_row("Target Node", link.get("target_node_id", ""))
            table.add_row("Relationship Type", label)

            if link.get("template_id"):
                table.add_row("Template", escape(link["template_id"]))

            table.add_row("Created", str(link.get("created_at", "")))

            if link.get("updated_at"):
                table.add_row("Updated", str(link.get("updated_at")))

            console.print(table)

            # Show properties if present
            properties = link.get("properties", {})
            if properties:
                console.print("\n[cyan]Properties:[/cyan]")
                for key, value in properties.items():
                    console.print(f"  [dim]{escape(str(key))}:[/dim] {escape(str(value))}")

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
