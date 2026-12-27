# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Build command - Compile axiomatize.yaml into a runtime database.

Uses the core ComposeService to resolve packages, download from Lexicon,
and merge into a unified knowledge database.

Example:
    chaoscypher compose build
    chaoscypher compose build --config my-compose.yaml
    chaoscypher compose build --no-clean
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import click
from rich.markup import escape

from chaoscypher_cli.commands.lexicon.login import (
    get_auth_config,
    get_lexicon_url,
    why_not_signed_in,
)
from chaoscypher_cli.utils.console import (
    echo_wait,
    get_console,
    print_error,
    print_failure,
    print_success,
)
from chaoscypher_core.exceptions import ExternalServiceError
from chaoscypher_core.services.compose import ComposeConfig, ComposeError, ComposeService


@click.command()
@click.option(
    "--config",
    "-c",
    default="axiomatize.yaml",
    type=click.Path(exists=True),
    help="Path to composition config file",
)
@click.option(
    "--clean/--no-clean",
    default=True,
    help="Replace the composed database before building (default: yes)",
)
@click.option(
    "--replace",
    is_flag=True,
    help="Delete a database in the output directory that no build made, and build in its place",
)
def build(config: str, clean: bool, replace: bool) -> None:
    """Compile axiomatize.yaml into a runtime database.

    Reads the composition configuration and resolves all referenced
    packages (from Lexicon or local), then merges them into a unified
    knowledge database ready for serving.

    Example:
        chaoscypher compose build
        chaoscypher compose build --config my-compose.yaml
        chaoscypher compose build --no-clean
    """
    if replace and not clean:
        msg = "--replace builds from nothing; leave out --no-clean"
        raise click.UsageError(msg)
    console = get_console()

    # Load configuration
    try:
        compose_config = ComposeConfig.from_yaml(Path(config))
    except FileNotFoundError:
        print_error(f"Config file not found: {config}")
        sys.exit(1)
    except Exception as e:
        print_error(f"Failed to load config: {e}")
        sys.exit(1)

    console.print(f"[cyan]Building composition:[/cyan] {escape(compose_config.name)}")
    console.print(f"  [dim]Config:[/dim] {escape(config)}")
    console.print(f"  [dim]Packages:[/dim] {len(compose_config.packages)}")
    console.print(f"  [dim]Strategy:[/dim] {compose_config.settings.merge_strategy.value}")
    console.print(f"  [dim]Output:[/dim] {escape(str(compose_config.resolved_output_dir))}")

    console.print(f"  [dim]Clean build:[/dim] {'Yes' if clean else 'No (upsert)'}")

    console.print()

    # Get auth and Lexicon URL
    auth = get_auth_config()
    lexicon_url = get_lexicon_url()

    if not auth:
        console.print(
            f"[yellow]Note:[/yellow] {why_not_signed_in()}. Lexicon packages may require authentication."
        )
        console.print("Run 'chaoscypher lexicon login' to authenticate.\n")

    async def do_build() -> Any:
        """Run the async ComposeService.build call."""
        service = ComposeService(auth=auth, lexicon_url=lexicon_url, say=echo_wait)
        return await service.build(compose_config, clean=clean, replace_unmarked=replace)

    try:
        console.print("[dim]Resolving packages...[/dim]")
        result = asyncio.run(do_build())

        if result.success:
            print_success(f"Built composition: {compose_config.name}")
            console.print(f"  [dim]Packages:[/dim] {len(result.packages_included)}")
            for pkg in result.packages_included:
                console.print(f"    • {escape(pkg)}")
            console.print(f"  [dim]Entities:[/dim] {result.total_entities:,}")
            console.print(f"  [dim]Relationships:[/dim] {result.total_relationships:,}")
            console.print(f"  [dim]Database:[/dim] {escape(str(result.output_dir))}")

            if result.warnings:
                console.print("\n[yellow]Warnings:[/yellow]")
                for warning in result.warnings:
                    console.print(f"  • {escape(warning)}")

            console.print("\n[dim]Next steps:[/dim]")
            console.print(f"  chaoscypher compose up -c {escape(config)}")
        else:
            print_failure("Build failed", result.errors)
            sys.exit(1)

    except ComposeError as e:
        print_error(f"Build failed: {e.message}")
        if e.details:
            for key, value in e.details.items():
                console.print(f"  [dim]{escape(str(key))}:[/dim] {escape(str(value))}")
        sys.exit(1)
    except ExternalServiceError as e:
        # A connection failure to the hub surfaces as a plain
        # ExternalServiceError (the resolver only wraps LexiconClientError)
        # — print the operator hint instead of a raw traceback.
        print_error(f"Cannot reach Lexicon Hub at {lexicon_url}: {e}")
        console.print(
            "  [dim]Set LEXICON_URL or run a local hub. "
            "Check connectivity with [cyan]curl -I "
            f"{lexicon_url}[/cyan].[/dim]",
        )
        sys.exit(1)
