# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Update command - Modify an existing template."""

from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING, Any

import click
from rich.console import Console
from rich.markup import escape

from chaoscypher_cli.commands.template.utils import parse_property
from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import print_caught_error
from chaoscypher_core.exceptions import NotFoundError


if TYPE_CHECKING:
    from chaoscypher_cli.context import CLIContext


console = Console()


def _embed_new_words(ctx: CLIContext, template_ids: list[str]) -> None:
    """Give templates with new words a vector of them: the command line has no queue to do it.

    The save stands if no model is set up or it does not answer; keyword search
    finds the template then. Nothing to do with vector search off.
    """
    if not template_ids:
        return
    try:
        provider = ctx.embedding_service
    except Exception:  # a cloud provider without its key, or an unknown provider
        console.print(
            "[yellow]The embedding model is not set up, so only keyword search finds "
            "this template by its new words.[/yellow]"
        )
        return
    if provider is None:
        return
    from chaoscypher_core.services.graph.management.embedding import (
        TemplateEmbeddingService,
        embed_template,
    )

    embeddings = TemplateEmbeddingService(provider)
    for template_id in template_ids:
        template = ctx.graph_repository.get_template(template_id)
        if template is None:
            continue
        try:
            asyncio.run(
                embed_template(
                    template,
                    embeddings,
                    graph=ctx.graph_repository,
                    search=ctx.search_repository,
                )
            )
        except Exception:
            console.print(
                "[yellow]The embedding model did not answer, so only keyword search finds "
                "this template by its new words.[/yellow]"
            )


@click.command()
@click.argument("template_id")
@click.option("--name", "-n", help="New template name")
@click.option("--description", help="New description")
@click.option("--add-property", "-a", multiple=True, help="Add property (name:type[:required])")
@click.option("--remove-property", "-r", multiple=True, help="Remove property by name")
@click.option("--database", "-d", default="default", help="Database name")
def update(
    template_id: str,
    name: str | None,
    description: str | None,
    add_property: tuple[str, ...],
    remove_property: tuple[str, ...],
    database: str,
) -> None:
    """Modify an existing template.

    TEMPLATE_ID is the unique identifier of the template to update
    (from `chaoscypher graph template list`).

    Property format: name:type[:required]
    Valid types: STRING, TEXT, INTEGER, FLOAT, BOOLEAN, DATE, DATETIME,
    URL, EMAIL, ENUM, JSON, NODE_REFERENCE, NODE_REFERENCE_LIST.
    (ENUM values and NODE_REFERENCE allowed types cannot be set from this
    syntax — use the web UI or API for those.)

    Example:
        chaoscypher graph template update tmpl_a1b2c3d4e5 --name "Individual"
        chaoscypher graph template update tmpl_a1b2c3d4e5 --description "A person entity"
        chaoscypher graph template update tmpl_a1b2c3d4e5 -a phone:string -a address:text
        chaoscypher graph template update tmpl_a1b2c3d4e5 -r obsolete_field
    """
    try:
        ctx = get_context(database_name=database)

        # Get existing template (raises NotFoundError if missing)
        existing = ctx.template_service.get_template(template_id)

        # Convert to dict if needed
        if hasattr(existing, "model_dump"):
            existing_dict = existing.model_dump()
        else:
            existing_dict = dict(existing) if not isinstance(existing, dict) else existing

        # Build updates
        updates: dict[str, Any] = {}

        if name:
            updates["name"] = name

        if description is not None:
            updates["description"] = description

        # Handle property updates
        if add_property or remove_property:
            properties = list(existing_dict.get("properties", []))

            # Remove properties
            if remove_property:
                property_names = {p.get("name") for p in properties}
                for prop_name in remove_property:
                    if prop_name in property_names:
                        properties = [p for p in properties if p.get("name") != prop_name]
                        console.print(f"  [dim]Removing property:[/dim] {escape(prop_name)}")
                    else:
                        console.print(f"[yellow]Property not found:[/yellow] {escape(prop_name)}")

            # Add new properties
            for prop_str in add_property:
                try:
                    prop = parse_property(prop_str)
                    # Check for duplicates
                    if any(p.get("name") == prop["name"] for p in properties):
                        console.print(
                            f"[yellow]Property already exists:[/yellow] {escape(prop['name'])}"
                        )
                        continue
                    properties.append(prop)
                    console.print(
                        f"  [dim]Adding property:[/dim] {escape(prop['name'])} "
                        f"({prop['property_type']})"
                    )
                except ValueError as e:
                    print_caught_error(e, console=console)
                    sys.exit(1)

            updates["properties"] = properties

        if not updates:
            console.print("[yellow]No updates specified.[/yellow]")
            return

        # Apply updates - import models here to avoid slow startup
        from chaoscypher_core.models import PropertyDefinition, PropertyType, TemplateUpdate

        console.print(f"[cyan]Updating template:[/cyan] {escape(template_id)}")

        # Convert properties to PropertyDefinition if present
        property_defs = None
        if "properties" in updates:
            property_defs = [
                PropertyDefinition(
                    name=str(p.get("name", "")),
                    display_name=str(
                        p.get("display_name", str(p.get("name", "")).replace("_", " ").title())
                    ),
                    property_type=PropertyType(str(p.get("property_type", "STRING")).lower()),
                    required=bool(p.get("required", False)),
                )
                for p in updates["properties"]
            ]

        template_update = TemplateUpdate(
            name=updates.get("name"),
            description=updates.get("description"),
            properties=property_defs,
        )
        ctx.template_service.update_template(template_id, template_update)

        console.print("[green]✓ Template updated successfully![/green]")
        _embed_new_words(ctx, ctx.template_service.take_reworded())

        if name:
            console.print(f"  [dim]Name:[/dim] {escape(name)}")

        if description is not None:
            console.print(f"  [dim]Description:[/dim] {escape(description)}")

    except NotFoundError:
        console.print(f"[red]Template not found:[/red] {escape(template_id)}")
        sys.exit(1)
    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
