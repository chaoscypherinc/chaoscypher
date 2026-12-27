# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Get command - Show workflow details."""

import json
import sys
from typing import Any

import click
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import CommandConsole, print_caught_error, print_json, print_yaml


console = CommandConsole()


@click.command()
@click.argument("workflow_id")
@click.option(
    "--format",
    "-f",
    "output_format",
    default="table",
    type=click.Choice(["table", "json", "yaml"]),
    help="Output format",
)
@click.option("--database", "-d", default="default", help="Database name")
def get(workflow_id: str, output_format: str, database: str) -> None:
    """Show details of a specific workflow.

    WORKFLOW_ID is the unique identifier or name of the workflow.

    Example:
        chaoscypher graph workflow get entity-extraction
        chaoscypher graph workflow get wf-123 --format json
    """
    try:
        ctx = get_context(database_name=database)

        workflow = ctx.workflow_service.get_workflow(workflow_id)

        if not workflow:
            # Try to find by name
            workflows = ctx.workflow_service.list_workflows()
            matching = [w for w in workflows if w.get("name") == workflow_id]

            if not matching:
                console.print(f"[red]Workflow not found:[/red] {escape(workflow_id)}")
                sys.exit(1)

            workflow = matching[0]

        # workflow_service returns a TypedDict — already a plain dict at runtime.
        # Copy so we can mutate (add steps) without altering the cached value.
        workflow_dict: dict[str, Any] = dict(workflow)

        # Get steps
        steps = ctx.workflow_service.list_workflow_steps(workflow_dict.get("id", workflow_id))

        if output_format == "json":
            workflow_dict["steps"] = steps
            print_json(json.dumps(workflow_dict, indent=2, default=str))

        elif output_format == "yaml":
            try:
                workflow_dict["steps"] = steps
                print_yaml(workflow_dict)
            except ImportError:
                console.print("[yellow]YAML output requires PyYAML. Using JSON.[/yellow]")
                workflow_dict["steps"] = steps
                print_json(json.dumps(workflow_dict, indent=2, default=str))

        else:  # table format
            name = workflow_dict.get("name", workflow_id)
            is_active = workflow_dict.get("is_active", True)

            # Status badge
            status_badge = "[green]active[/green]" if is_active else "[yellow]inactive[/yellow]"

            console.print(
                Panel(
                    f"[bold]{escape(name)}[/bold] {status_badge}\n"
                    f"[dim]ID: {workflow_dict.get('id', workflow_id)}[/dim]",
                    title="Workflow",
                    border_style="cyan",
                )
            )

            # Basic info
            info_table = Table(show_header=False, box=None)
            info_table.add_column("Field", style="dim", width=20)
            info_table.add_column("Value", style="white")

            if workflow_dict.get("description"):
                info_table.add_row("Description", escape(workflow_dict["description"]))

            info_table.add_row(
                "Active", "[green]Yes[/green]" if is_active else "[yellow]No[/yellow]"
            )
            info_table.add_row("Created", str(workflow_dict.get("created_at", "")))

            if workflow_dict.get("updated_at"):
                info_table.add_row("Updated", str(workflow_dict.get("updated_at")))

            if workflow_dict.get("last_executed_at"):
                info_table.add_row("Last Run", str(workflow_dict.get("last_executed_at")))

            console.print(info_table)

            # Steps
            if steps:
                console.print("\n[cyan]Steps:[/cyan]")

                step_table = Table(show_header=True, box=None)
                step_table.add_column("#", style="dim", width=3)
                step_table.add_column("Name", style="cyan")
                step_table.add_column("Tool Type", style="white")
                step_table.add_column("Tool ID", style="dim")

                for i, step in enumerate(steps, 1):
                    step_table.add_row(
                        str(step.get("step_number", i)),
                        escape(step.get("name") or "Unnamed"),
                        step.get("tool_type", "N/A"),
                        escape(step.get("tool_id") or "N/A"),
                    )

                console.print(step_table)
            else:
                console.print("\n[dim]No steps defined.[/dim]")

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
