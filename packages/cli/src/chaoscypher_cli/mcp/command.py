# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
# ruff: noqa: D301  -- Click \x08 paragraph escape, intentional non-raw docstring.

"""CLI command for starting the MCP server.

Starts a stdio-based MCP server that exposes Chaos Cypher's knowledge
graph tools to MCP-compatible hosts (Claude Desktop, Cursor, etc.).
"""

import asyncio
import sys
from typing import TYPE_CHECKING, Any, cast

import click
import structlog

from chaoscypher_cli.context import get_context, get_database_name
from chaoscypher_cli.mcp.stdin_lines import StdinLines
from chaoscypher_cli.utils.signals import Termination, cancelled_by_signal


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from chaoscypher_core.models import MCPMode


logger = structlog.get_logger(__name__)


@click.command()
@click.option(
    "--database",
    "-d",
    default=None,
    help="Database name (default: from settings)",
)
@click.option(
    "--mode",
    "-m",
    # MCPMode's values, written out so `--help` does not import core.
    type=click.Choice(["read", "write"]),  # noqa: CC053 - pinned by test_choices_follow_core
    default=None,
    help="Tool access mode (default: from settings, usually 'read')",
)
@click.option(
    "--profile",
    "-p",
    # TOOL_PROFILES' names, written out for the same reason (pinned by the same test).
    type=click.Choice(["full", "memory"]),
    default=None,
    help="Tool profile to serve (default: from settings, usually 'full'); "
    "'memory' serves the memory tools only",
)
@click.option(
    "--server-extraction",
    is_flag=True,
    help="Use server-side LLM for extraction instead of client-driven",
)
def mcp(
    database: str | None, mode: str | None, profile: str | None, server_extraction: bool
) -> None:
    """Start an MCP server over stdio.

    Exposes Chaos Cypher knowledge graph tools to MCP-compatible hosts
    like Claude Desktop, Cursor, and Windsurf.

    By default, extraction is client-driven: the MCP client (e.g. Claude)
    performs entity extraction itself after indexing. Use --server-extraction
    to have the server's LLM handle extraction instead.

    A database blocked on a pending or failed migration is served by the
    maintenance server (upgrade_status / apply_upgrade) only with --mode
    write; in read mode (the default) the command exits with an error.

    \x08
    Configure in Claude Desktop:
        {"mcpServers": {"chaoscypher": {"command": "chaoscypher", "args": ["mcp"]}}}
    """
    # A database named on the command line is served as given, the literal "default" included
    # (2026-10-20: the flag chain read `-d default` as "no choice"; `mount` already passed this).
    serve_stdio(
        database=database,
        mode=mode,
        profile=profile,
        server_extraction=server_extraction,
        explicit_database=database is not None,
    )


def serve_stdio(
    database: str | None = None,
    mode: str | None = None,
    server_extraction: bool = False,
    *,
    profile: str | None = None,
    explicit_database: bool = False,
) -> None:
    """Serve the knowledge graph over MCP stdio until the client disconnects.

    The body of ``chaoscypher mcp``, factored out so ``chaoscypher mount``
    can import a package and then hand the same database to the same
    server without re-implementing the migration gate or the
    maintenance-mode routing. Blocks for the lifetime of the MCP session.

    Args:
        database: Database name (``None`` resolves from settings / env).
        mode: ``"read"`` / ``"write"`` tool-access override, or ``None`` to
            use the configured ``mcp.mode``.
        profile: ``"full"`` / ``"memory"`` tool-profile override, or ``None``
            to use the configured ``mcp.profile``.
        server_extraction: Use the server's own LLM for extraction instead
            of the default client-driven flow.
        explicit_database: Treat ``database`` as the exact database to serve,
            including the literal ``"default"`` (which the flag-resolution
            chain would otherwise read as "unset"). ``mount`` passes this.
    """
    # MCP stdio transport uses stdout for JSON-RPC protocol messages.
    # All logging MUST go to stderr to avoid corrupting the protocol stream.
    from chaoscypher_cli.log_setup import configure_cli_logging

    configure_cli_logging(stream=sys.stderr)

    # Run the same startup migration the Engine would run, BEFORE building the
    # heavy Engine. With auto_apply_destructive on (default) this heals the DB
    # to head; with it off and a destructive migration pending (or a failed
    # backup preflight) it records a blocked upgrade-state and returns without
    # raising. Routing on that record here — rather than letting get_context()
    # build the Engine first — means we never wire an Engine against a blocked,
    # behind-head schema, and a blocked DB starts a maintenance-mode server
    # instead of dying before the stdio handshake (the opaque -32000 this fixes).
    from chaoscypher_core.database.engine import get_db_path
    from chaoscypher_core.database.migrations.startup import run_startup_migrations
    from chaoscypher_core.database.migrations.state import get_upgrade_state

    db_name = database if (explicit_database and database) else get_database_name(database)
    db_path = get_db_path(db_name)
    try:
        run_startup_migrations(db_path)
    except Exception:
        # The gate is designed to be silent; only a genuine apply error reaches
        # here. Log to stderr and fall through to the state check, which routes
        # to maintenance mode so the client gets an actionable message.
        logger.error("mcp_startup_migration_error", database=db_name)  # noqa: TRY400
        logger.debug("mcp_startup_migration_error_traceback", exc_info=True)

    state = get_upgrade_state(db_path)

    # Loaded before the first request: the handlers work in threads, and two of them that
    # import our modules for the first time at once can fail each other.
    from mcp.server.stdio import stdio_server

    from chaoscypher_core.utils.first_use import load_own_modules

    load_own_modules()

    closers: list[Callable[[], Awaitable[None]]] = []
    if state.ready:
        ctx = get_context(database_name=db_name, explicit_database=explicit_database)

        from pydantic import ValidationError

        try:
            if mode:
                # the --mode click.Choice above guarantees the value
                ctx.settings.mcp.mode = cast("MCPMode", mode)
            if profile:
                # the --profile click.Choice above guarantees the value; MCPSettings
                # re-checks the configured ``mcp.tools`` against it on assignment
                ctx.settings.mcp.profile = profile
            if server_extraction:
                ctx.settings.mcp.auto_extract = True
        except ValidationError as exc:
            raise click.ClickException("; ".join(e["msg"] for e in exc.errors())) from exc

        from chaoscypher_cli.benchmark.naive_retrieval import naive_retriever_factory
        from chaoscypher_core.mcp.memory_link import MemoryLinker
        from chaoscypher_core.mcp.server import create_mcp_server

        engine = ctx._engine  # noqa: SLF001
        if engine is None:
            msg = "Engine not initialized — context.connect() must be called first"
            raise RuntimeError(msg)
        # The benchmark's naive retrieval rung (llama-index) is the CLI's
        # optional extra; Core takes it as a factory and never imports it.
        # The links remember leaves running when its wait runs out: closed when the
        # client disconnects, so each memory's claim is given back (back to pending).
        linker = MemoryLinker(engine)
        closers.append(linker.close)
        server = create_mcp_server(
            engine, naive_retriever=naive_retriever_factory, linker=linker, closers=closers
        )
        logger.info(
            "mcp_server_starting",
            database=ctx.database_name,
            mode=ctx.settings.mcp.mode,
            profile=ctx.settings.mcp.profile,
            auto_extract=ctx.settings.mcp.auto_extract,
        )
    else:
        # Blocked DB: start the degraded maintenance-mode server (no Engine).
        # This is the MCP analog of the web maintenance page — never invisible.
        # Resolve the EFFECTIVE mode. This branch never builds a context, so
        # the configured `mcp.mode` has to be read directly — testing the Click
        # flag alone honoured read-only only when the operator typed it, while
        # `mode: read` (the MCPSettings default) sailed past the guard. The
        # documented Claude Desktop invocation passes no flag, so it took the
        # unguarded path and advertised the destructive `apply_upgrade` tool.
        from chaoscypher_core.app_config import get_settings

        effective_mode = mode or get_settings().mcp.mode

        if effective_mode == "read":
            # The maintenance server cannot honor read-only: its purpose
            # includes destructive repair (apply_upgrade). Refuse loudly
            # instead of silently dropping the operator's read-only intent.
            source = "--mode read" if mode else "the configured mcp.mode: read"
            logger.error(
                "mcp_maintenance_refuses_read_mode",
                database=db_name,
                blocked_on=state.blocked_on,
                mode_source="flag" if mode else "settings",
            )
            msg = (
                f"Database '{db_name}' is in maintenance mode, which cannot honor "
                f"{source}: maintenance tools include destructive repair "
                "(e.g. apply_upgrade). Re-run with --mode write to use the "
                "maintenance server, or repair the database first."
            )
            raise click.ClickException(msg)

        from chaoscypher_core.mcp.maintenance import create_maintenance_mcp_server

        server = create_maintenance_mcp_server(db_name)
        logger.warning(
            "mcp_server_maintenance_mode",
            database=db_name,
            blocked_on=state.blocked_on,
            message=state.message,
        )

    stopped = Termination()
    asyncio.run(_serve(server, closers, stdio_server, stopped))
    if stopped.exit_code is not None:
        sys.exit(stopped.exit_code)


async def _serve(
    server: Any,
    closers: Sequence[Callable[[], Awaitable[None]]],
    stdio_server: Any,
    stopped: Termination,
) -> None:
    """Serve over stdio until the client disconnects, SIGTERM or Ctrl-C, then run ``closers``.

    ``stopped.signal`` says which signal ended it, if one did. Stdin is read by
    :class:`StdinLines`, so the cancellation does not wait for the client's next line.
    """
    from chaoscypher_core.utils.closers import run_closers

    async with cancelled_by_signal() as stop:
        try:
            async with stdio_server(stdin=cast("Any", StdinLines())) as (read_stream, write_stream):
                await server.run(
                    read_stream,
                    write_stream,
                    server.create_initialization_options(),
                )
        finally:
            await run_closers(closers)
    stopped.signal = stop.signal
