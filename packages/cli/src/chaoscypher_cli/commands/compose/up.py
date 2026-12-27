# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Up command - Build and run the composition.

Uses the core ComposeService to build the database and start the server.

Example:
    chaoscypher compose up
    chaoscypher compose up --port 9000
    chaoscypher compose up --detach
    chaoscypher compose up --build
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
    "--port",
    "-p",
    type=int,
    help="API port (overrides config setting)",
)
@click.option(
    "--detach",
    "-d",
    is_flag=True,
    help="Run in background",
)
@click.option(
    "--build",
    "-b",
    "rebuild",
    is_flag=True,
    help="Force rebuild before starting",
)
def up(
    config: str,
    port: int | None,
    detach: bool,
    rebuild: bool,
) -> None:
    """Run the composition defined in axiomatize.yaml.

    Starts a knowledge server from the composed packages.
    Builds the database if it doesn't exist or if --build is specified.

    Example:
        chaoscypher compose up
        chaoscypher compose up --port 9000
        chaoscypher compose up --detach
        chaoscypher compose up --build
    """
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

    # Override port if specified ("is not None" so --port 0 — bind an
    # ephemeral port — is not silently ignored)
    if port is not None:
        compose_config.settings.port = port

    console.print(f"[cyan]Starting composition:[/cyan] {escape(compose_config.name)}")
    console.print(f"  [dim]Config:[/dim] {escape(config)}")
    console.print(f"  [dim]API port:[/dim] {compose_config.settings.port}")

    if rebuild:
        console.print("  [dim]Force rebuild:[/dim] Yes")
    if detach:
        console.print("  [dim]Detached mode:[/dim] Yes")

    console.print()

    # Get auth and Lexicon URL
    auth = get_auth_config()
    lexicon_url = get_lexicon_url()

    if not auth:
        console.print(
            f"[yellow]Note:[/yellow] {why_not_signed_in()}. Lexicon packages may require authentication."
        )
        console.print("Run 'chaoscypher lexicon login' to authenticate.\n")

    async def do_up() -> Any:
        """Run the async ComposeService.up call."""
        service = ComposeService(auth=auth, lexicon_url=lexicon_url, say=echo_wait)
        return await service.up(compose_config, rebuild=rebuild, detach=detach)

    try:
        result = asyncio.run(do_up())

        if result.success:
            if detach:
                print_success("Composition started in background")
                console.print(
                    f"  [dim]Server:[/dim] http://localhost:{compose_config.settings.port}"
                )
                console.print("\n[dim]To stop:[/dim]")
                console.print(f"  chaoscypher compose down -c {escape(config)}")
            else:
                print_success("Composition stopped")
        else:
            print_failure("Failed to start composition", result.errors)
            sys.exit(1)

    except ComposeError as e:
        print_error(f"Failed to start: {e.message}")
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

    except KeyboardInterrupt:
        console.print("\n[yellow]Shutting down...[/yellow]")
