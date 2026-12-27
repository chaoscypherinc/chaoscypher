# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Create node command - Add a new node to the knowledge graph."""

import sys

import click
from rich.console import Console
from rich.markup import escape
from rich.prompt import Confirm, Prompt

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import print_caught_error
from chaoscypher_cli.utils.properties import parse_properties
from chaoscypher_cli.utils.templates import find_template


console = Console()


@click.command()
@click.option(
    "--template",
    "-t",
    help="Template for the node: its ID or exact name (required unless --interactive)",
)
@click.option("--label", "-l", help="Label/name of the node (required unless --interactive)")
@click.option(
    "--property", "-p", multiple=True, help="Property in key=value format (can specify multiple)"
)
@click.option("--json-props", "-j", help="Properties as JSON string")
@click.option("--database", "-d", default="default", help="Database name")
@click.option("--interactive", "-i", is_flag=True, help="Use interactive wizard")
def create(
    template: str | None,
    label: str | None,
    property: tuple[str, ...],
    json_props: str | None,
    database: str,
    interactive: bool,
) -> None:
    """Add a new node to the knowledge graph.

    Creates a node using either an interactive wizard or command-line flags.

    Example:
        chaoscypher graph node create -t system_template_person -l "John Doe"
        chaoscypher graph node create -t system_template_person -l "Jane" -p role=CEO -p department=Executive
        chaoscypher graph node create -t system_template_event -l "Meeting" -j '{"date": "2024-01-15"}'
        chaoscypher graph node create --interactive
    """
    try:
        ctx = get_context(database_name=database)

        if interactive:
            # Interactive wizard
            console.print("[cyan]Interactive Node Creation Wizard[/cyan]\n")

            # List available templates
            templates_result = ctx.template_service.list_templates(template_type="node")
            templates = templates_result.get("data", [])

            if not templates:
                console.print("[yellow]No templates found. Create a template first.[/yellow]")
                console.print("  Use: chaoscypher graph template create")
                sys.exit(1)

            console.print("[dim]Available templates:[/dim]")
            for t in templates:
                console.print(f"  • {escape(str(t['id']))} - {escape(str(t['name']))}")
            more = templates_result.get("pagination", {}).get("total", 0) - len(templates)
            if more > 0:
                console.print(f"  … {more} more: chaoscypher graph template list --type node")

            chosen = Prompt.ask("\nTemplate ID or name", default=templates[0]["id"])
            template_id, template_data = find_template(ctx.template_service, chosen, "node")
            node_label = Prompt.ask("Node label")

            if template_data:
                props_def = template_data.get("properties", [])
                if props_def:
                    console.print("\n[dim]Template properties:[/dim]")
                    properties = {}
                    for prop in props_def:
                        prop_name = prop.get("name", "")
                        prop_type = prop.get("property_type", "STRING")
                        required = prop.get("required", False)
                        default = prop.get("default_value")

                        prompt_text = f"  {escape(str(prop_name))} ({escape(str(prop_type))})"
                        if required:
                            prompt_text += escape(" [required]")

                        value = Prompt.ask(prompt_text, default=default or "")
                        if value:
                            properties[prop_name] = value
                else:
                    properties = {}
            else:
                properties = {}

            if Confirm.ask("\nCreate this node?", default=True):
                pass  # Continue with creation
            else:
                console.print("[yellow]Cancelled.[/yellow]")
                return

        else:
            if not template or not label:
                console.print("[red]Error:[/red] --template and --label are required")
                console.print("  Use: --template <id or name> --label <label> or --interactive")
                sys.exit(1)
            properties = parse_properties(property, json_props, console)
            template_id, _ = find_template(ctx.template_service, template, "node")
            node_label = label

        # Create the node - import model here to avoid slow startup
        from chaoscypher_core.models import NodeCreate

        console.print("\n[cyan]Creating node...[/cyan]")

        node_create = NodeCreate(
            template_id=template_id,
            label=node_label,
            properties=properties,
        )
        result = ctx.node_service.create_node(node_create)

        console.print("[green]✓ Node created successfully![/green]")
        console.print(f"  [dim]ID:[/dim] {escape(str(result['id']))}")
        console.print(f"  [dim]Template:[/dim] {escape(str(result['template_id']))}")
        console.print(f"  [dim]Label:[/dim] {escape(str(result['label']))}")

        if result.get("properties"):
            console.print("  [dim]Properties:[/dim]")
            for k, v in result["properties"].items():
                console.print(f"    • {escape(str(k))}: {escape(str(v))}")

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
