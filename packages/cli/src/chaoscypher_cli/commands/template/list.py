# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""List command - Show available templates."""

import json
import sys
from typing import get_args

import click
from rich.markup import escape
from rich.table import Table

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import CommandConsole, print_caught_error, print_json, print_yaml
from chaoscypher_core.app_config import get_settings
from chaoscypher_core.models import ElementKind


console = CommandConsole()


@click.command("list")
@click.option(
    "--format",
    "-f",
    "output_format",
    default="table",
    type=click.Choice(["table", "json", "yaml"]),
    help="Output format",
)
@click.option(
    "--verbose", "-v", is_flag=True, help="Show detailed information including properties"
)
@click.option(
    "--type",
    "-t",
    "template_type",
    type=click.Choice(list(get_args(ElementKind))),
    help="Filter by template type",
)
@click.option("--page", "-p", default=1, type=click.IntRange(min=1), help="Page number")
@click.option(
    "--limit",
    "-l",
    type=click.IntRange(min=1),
    default=lambda: get_settings().cli.list_page_size,
    show_default="from settings.cli.list_page_size",
    help="Items per page",
)
@click.option("--database", "-d", default="default", help="Database name")
def list_templates(
    output_format: str,
    verbose: bool,
    template_type: str | None,
    page: int,
    limit: int,
    database: str,
) -> None:
    """Show available templates in the knowledge graph.

    Lists templates defined in the database, with pagination.

    Example:
        chaoscypher graph template list
        chaoscypher graph template list --format json
        chaoscypher graph template list --verbose
        chaoscypher graph template list --type node
        chaoscypher graph template list --page 2 --limit 100
    """
    try:
        ctx = get_context(database_name=database)

        # Get templates
        result = ctx.template_service.list_templates(
            template_type=template_type,
            page=page,
            page_size=limit,
        )
        templates = result.get("data", [])

        if output_format == "json":
            print_json(json.dumps(templates, indent=2, default=str))

        elif output_format == "yaml":
            try:
                print_yaml(templates)
            except ImportError:
                console.print("[yellow]YAML output requires PyYAML. Using JSON.[/yellow]")
                print_json(json.dumps(templates, indent=2, default=str))

        else:  # table format
            if not templates:
                console.print("[dim]No templates found.[/dim]")
                console.print("\nCreate one with: chaoscypher graph template create --interactive")
                return

            table = Table(title="Templates", show_header=True)
            table.add_column("ID", style="dim")
            table.add_column("Name", style="cyan")
            table.add_column("Type", style="green")

            if verbose:
                table.add_column("Properties", style="white")
                table.add_column("Description", style="dim")

            for t in templates:
                row = [
                    t.get("id", ""),
                    t.get("name", ""),
                    t.get("template_type", "node"),
                ]

                if verbose:
                    # Format properties
                    props = t.get("properties", [])
                    if props:
                        props_str = ", ".join(
                            f"{p.get('name', '')}:{p.get('property_type', 'STRING').lower()}"
                            for p in props[:3]
                        )
                        if len(props) > 3:
                            props_str += f" (+{len(props) - 3} more)"
                    else:
                        props_str = "(none)"

                    row.append(props_str)
                    row.append(
                        t.get("description", "")[:40] + "..."
                        if len(t.get("description", "")) > 40
                        else t.get("description", "")
                    )

                table.add_row(*(escape(cell) for cell in row))

            console.print(table)

            # Summary
            pagination = result.get("pagination", {})
            total = pagination.get("total", len(templates))
            total_pages = pagination.get("total_pages", 1)
            current_page = pagination.get("page", page)

            console.print(
                f"\n[dim]Page {current_page}/{total_pages} • Total: {total} template(s)[/dim]"
            )

            if current_page < total_pages:
                console.print(
                    f"[dim]Next page: chaoscypher graph template list --page {current_page + 1}[/dim]"
                )

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
