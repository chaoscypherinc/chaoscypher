# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Create link command - Link two nodes together."""

import sys

import click
from rich.console import Console
from rich.markup import escape

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import print_caught_error
from chaoscypher_cli.utils.properties import parse_properties
from chaoscypher_cli.utils.templates import find_template


console = Console()


@click.command()
@click.argument("source_node")
@click.argument("target_node")
@click.option(
    "--type",
    "-t",
    "link_type",
    required=True,
    help="ID or exact name of the edge template (e.g. 'system_edge_works_at'); 'graph template list --type edge' lists them",
)
@click.option("--label", "-l", help="Label for the link (default: the template's name)")
@click.option(
    "--property", "-p", multiple=True, help="Property in key=value format (can specify multiple)"
)
@click.option("--json-props", "-j", help="Properties as JSON string")
@click.option("--bidirectional", "-b", is_flag=True, help="Create link in both directions")
@click.option("--database", "-d", default="default", help="Database name")
def create(
    source_node: str,
    target_node: str,
    link_type: str,
    label: str | None,
    property: tuple[str, ...],
    json_props: str | None,
    bidirectional: bool,
    database: str,
) -> None:
    """Create a link between two nodes.

    SOURCE_NODE is the starting node ID.
    TARGET_NODE is the ending node ID.

    Example:
        chaoscypher graph link create person-1 company-1 --type system_edge_works_at
        chaoscypher graph link create node-1 node-2 -t system_edge_related_to --bidirectional
        chaoscypher graph link create a b -t system_edge_influences -l "strongly influences"
        chaoscypher graph link create a b -t system_edge_works_at -p since=2020
    """
    try:
        properties = parse_properties(property, json_props, console)
        ctx = get_context(database_name=database)

        # A missing end raises NotFoundError, which names the node.
        ctx.node_service.get_node(source_node)
        ctx.node_service.get_node(target_node)
        template_id, template = find_template(ctx.template_service, link_type, "edge")

        # Import model here to avoid slow startup
        from chaoscypher_core.models import EdgeCreate

        console.print(
            f"[cyan]Creating link:[/cyan] {escape(str(source_node))} → {escape(str(target_node))}"
        )
        label = label or template["name"]
        console.print(f"  [dim]Type:[/dim] {escape(template_id)}")
        console.print(f"  [dim]Label:[/dim] {escape(label)}")

        # Create the link
        edge_create = EdgeCreate(
            template_id=template_id,
            source_node_id=source_node,
            target_node_id=target_node,
            label=label,
            properties=properties,
        )
        result = ctx.edge_service.create_edge(edge_create)

        console.print("[green]✓ Link created successfully![/green]")
        console.print(f"  [dim]ID:[/dim] {escape(str(result.get('id')))}")

        # Create reverse link if bidirectional
        if bidirectional:
            console.print(
                f"\n[cyan]Creating reverse link:[/cyan] {escape(str(target_node))} → {escape(str(source_node))}"
            )

            reverse_edge_create = EdgeCreate(
                template_id=template_id,
                source_node_id=target_node,
                target_node_id=source_node,
                label=label,
                properties=properties,
            )
            reverse_result = ctx.edge_service.create_edge(reverse_edge_create)

            console.print("[green]✓ Reverse link created![/green]")
            console.print(f"  [dim]ID:[/dim] {escape(str(reverse_result.get('id')))}")

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
