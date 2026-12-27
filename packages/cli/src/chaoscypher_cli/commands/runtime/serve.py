# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Serve command - Start local API server.

Launches Cortex for local knowledge graph access.
"""

import os
import subprocess
import sys
from typing import Any, cast

import click
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from chaoscypher_cli.context import get_context
from chaoscypher_cli.utils.console import print_caught_error
from chaoscypher_core.app_config import get_settings
from chaoscypher_core.utils.network_access import (
    ALL_ADDRESSES,
    NetworkAccess,
    Refusal,
    in_container,
    is_loopback,
)


# FastAPI Query() defaults must be evaluated at module import (they go into the
# OpenAPI schema), so we resolve the page size once here. Operators changing
# settings.cli.serve_default_page_size after server startup must restart `serve`.
_SERVE_PAGE_SIZE = get_settings().cli.serve_default_page_size

console = Console()


@click.command()
@click.option(
    "--port",
    "-p",
    # Live settings, not the bare CLISettings() schema default — a
    # cli.api_port set in settings.yaml must be honored. The callable
    # default defeats Click's type inference, hence the explicit type.
    type=int,
    default=lambda: get_settings().cli.api_port,
    show_default="settings cli.api_port",
    help="API port",
)
@click.option(
    "--host",
    "-h",
    "host_addr",
    default=None,
    show_default="this computer only, or all addresses after `network-access home-network`",
    help="Address to listen on",
)
@click.option("--database", "-d", default="default", help="Database to serve")
@click.option("--reload", is_flag=True, help="Auto-reload on file changes (dev mode)")
def serve(
    port: int,
    host_addr: str | None,
    database: str,
    reload: bool,
) -> None:
    """Start the local API server.

    Launches Cortex for access to the knowledge graph.

    Example:
        chaoscypher serve
        chaoscypher serve --port 9000
        chaoscypher serve --database my-project
        chaoscypher serve --reload
    """
    try:
        # Initialize context to verify database and get paths
        ctx = get_context(database_name=database)
        # The database that was opened: ``database`` is Click's "default" when no flag was
        # given, and the context resolves that to the current database (``db switch``).
        database = ctx.database_name

        # Check if Cortex is installed
        cortex_available = False
        try:
            import importlib.util

            cortex_available = importlib.util.find_spec("chaoscypher_cortex") is not None
        except ImportError:
            pass
        shown = host_addr or "localhost"
        host_addr = _listen_on(host_addr, has_sign_in=cortex_available)

        # Display startup info
        console.print(
            Panel(
                f"[bold]ChaosCypher Local Server[/bold]\n\n"
                f"[dim]Database:[/dim] {database}\n"
                f"[dim]API URL:[/dim] http://{shown}:{port}\n"
                f"[dim]Data dir:[/dim] {ctx.database_dir}",
                title="Server",
                border_style="cyan",
            )
        )

        # Show database stats
        stats = ctx.get_stats()
        console.print("\n[cyan]Database Statistics:[/cyan]")
        console.print(f"  Nodes: {stats.get('nodes', 0)}")
        console.print(f"  Edges: {stats.get('edges', 0)}")
        console.print(f"  Templates: {stats.get('templates', 0)}")

        # Set environment for server
        env = os.environ.copy()
        # ``current_database`` is the top-level setting; ``CHAOSCYPHER_DATABASE`` read as
        # the ``database:`` section and emptied it in the child (2026-10-19 audit).
        env.pop("CHAOSCYPHER_DATABASE", None)
        env["CHAOSCYPHER_CURRENT_DATABASE"] = database
        env["CHAOSCYPHER_DATA_DIR"] = str(ctx.data_dir)

        if cortex_available:
            console.print("\n[green]Starting Cortex...[/green]")
            console.print("[dim]Press Ctrl+C to stop[/dim]\n")

            cmd = [
                sys.executable,
                "-m",
                "chaoscypher_cortex.main",
                "start",
                "--host",
                host_addr,
                "--port",
                str(port),
            ]

            if reload:
                cmd.append("--reload")

            try:
                subprocess.run(cmd, env=env, check=True)
            except subprocess.CalledProcessError as e:
                console.print(f"[red]Error:[/red] Server failed with exit code {e.returncode}")
                sys.exit(e.returncode)
        else:
            console.print(
                Panel(
                    "[yellow]chaoscypher-cortex is not installed.[/yellow]\n\n"
                    "[bold]Lightweight read-only fallback active[/bold] — "
                    "GET-only API with no auth, dev-mode CORS, no queue/workers.\n"
                    "Suitable for quick local inspection only.\n\n"
                    "For the full server install with:\n"
                    "  [cyan]pip install chaoscypher-cortex[/cyan]\n"
                    "or include the bundled extra:\n"
                    "  [cyan]pip install 'chaoscypher-cli[server]'[/cyan]",
                    title="Fallback server",
                    border_style="yellow",
                )
            )
            console.print("[dim]Press Ctrl+C to stop[/dim]\n")
            _run_builtin_server(database, host_addr, port, reload)

    except KeyboardInterrupt:
        console.print("\n[yellow]Server stopped.[/yellow]")

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)


def _listen_on(named: str | None, *, has_sign_in: bool) -> str:
    """The address to listen on: the named one, else what the network-access setting says.

    The fallback server has no sign-in, and DEV_MODE switches Cortex's off. Both stay on
    this computer whatever the setting: only a person who names another address opens them.
    """
    settings = get_settings()
    access = settings.security.network_access
    if named is not None:
        if access is NetworkAccess.THIS_COMPUTER and not is_loopback(named):
            console.print(
                f"[yellow]Listening on {escape(named)}. In a container the published port decides "
                "who can reach the server, not the network-access setting.[/yellow] "
                "For this computer only, publish the port on 127.0.0.1."
                if in_container()
                else f"[yellow]Listening on {escape(named)}, but only this computer is let in."
                "[/yellow] Change that with: chaoscypher network-access home-network"
            )
        return named
    if access is not NetworkAccess.HOME_NETWORK:
        return "localhost"
    if has_sign_in and not settings.dev_mode:
        return ALL_ADDRESSES
    console.print(
        "[yellow]Only this computer can reach the server: DEV_MODE switches the sign-in "
        "off.[/yellow]"
        if has_sign_in
        else "[yellow]Only this computer can reach the fallback server: it has no sign-in.[/yellow]"
    )
    return "localhost"


def _build_fallback_app(database: str) -> Any:
    """The fallback's read-only FastAPI app (no auth: the Host check is its only guard).

    The Host check blocks DNS rebinding: a page the user visits whose name re-resolves
    to 127.0.0.1 reaches this server same-origin, so CORS is never consulted, and
    without the check it could read the whole graph.
    """
    from fastapi import FastAPI, HTTPException, Query, Request, Response
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse

    from chaoscypher_cli.context import get_context
    from chaoscypher_core.utils.network_access import read_caller, read_surroundings, refusal

    # Create minimal FastAPI app
    app = FastAPI(
        title="ChaosCypher Query API (Fallback)",
        description="Lightweight local knowledge graph query API",
        version="0.1.0",
    )

    # Add CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(get_settings().cors.dev_fallback_origins),
        allow_credentials=True,
        allow_methods=["GET", "OPTIONS", "HEAD"],  # Read-only
        allow_headers=["Content-Type", "Authorization"],
    )

    # Added last, so it runs first: a request for another host is refused before CORS.
    # Cortex's rule (utils.network_access, settings re-read per request), without Cortex's
    # pre-setup bypass: a CLI install has no setup wizard to close it.
    @app.middleware("http")
    async def check_access(request: Request, call_next: Any) -> Response:
        """Answer only a request the network-access setting lets in; else a 421 or 403."""
        security = get_settings().security
        headers = {name.lower(): value for name, value in request.headers.items()}
        reason = refusal(
            read_caller(
                request.client.host if request.client else "unknown",
                headers,
                through_our_nginx=False,
            ),
            read_surroundings(),
            access=security.network_access,
            allowed_hosts=security.allowed_hosts,
            allow_external_access=security.allow_external_access,
        )
        if reason is None:
            return cast("Response", await call_next(request))
        return JSONResponse(
            {"error": reason, "allowed_hosts": list(security.allowed_hosts)},
            status_code=421 if reason is Refusal.HOST else 403,
        )

    # Health check endpoint
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "database": database}

    # Stats endpoint
    @app.get("/api/v1/stats")
    def get_stats() -> dict[str, Any]:
        ctx = get_context(database_name=database)
        return ctx.get_stats()

    # Nodes endpoint. Query(ge=1) on limit: a client-supplied limit=0
    # would otherwise ZeroDivisionError into a 500.
    @app.get("/api/v1/nodes")
    def list_nodes(
        limit: int = Query(_SERVE_PAGE_SIZE, ge=1),
        offset: int = Query(0, ge=0),
        template_id: str | None = None,
    ) -> dict[str, Any]:
        ctx = get_context(database_name=database)
        return ctx.node_service.list_nodes(
            template_id=template_id,
            page=offset // limit + 1,
            page_size=limit,
        )

    # Node by ID endpoint
    @app.get("/api/v1/nodes/{node_id}")
    def get_node(node_id: str) -> dict[str, Any]:
        ctx = get_context(database_name=database)
        node = ctx.node_service.get_node(node_id)
        if not node:
            raise HTTPException(status_code=404, detail="Node not found")
        return node

    # Edges endpoint
    @app.get("/api/v1/edges")
    def list_edges(
        limit: int = Query(_SERVE_PAGE_SIZE, ge=1),
        offset: int = Query(0, ge=0),
        source_node_id: str | None = None,
    ) -> dict[str, Any]:
        ctx = get_context(database_name=database)
        return ctx.edge_service.list_edges(
            source_node_id=source_node_id,
            page=offset // limit + 1,
            page_size=limit,
        )

    # Templates endpoint
    @app.get("/api/v1/templates")
    def list_templates() -> dict[str, Any]:
        ctx = get_context(database_name=database)
        return ctx.template_service.list_templates()

    # Template by ID endpoint
    @app.get("/api/v1/templates/{template_id}")
    def get_template(template_id: str) -> dict[str, Any]:
        ctx = get_context(database_name=database)
        template = ctx.template_service.get_template(template_id)
        if not template:
            raise HTTPException(status_code=404, detail="Template not found")
        return template

    return app


def _run_builtin_server(database: str, host: str, port: int, reload: bool) -> None:
    """Run the built-in lightweight server as fallback.

    This is used when chaoscypher-cortex is not installed.
    Provides basic read-only API endpoints.
    """
    try:
        import uvicorn

        app = _build_fallback_app(database)

        console.print("[green]Fallback server starting...[/green]")

        # uvicorn's reload mode needs an import string, not an app object —
        # passing reload=True here would make uvicorn refuse to start. The
        # fallback app is built inline, so reload simply isn't supported.
        if reload:
            console.print(
                "[yellow]--reload is only supported by the full Cortex server; "
                "ignoring it for the fallback server.[/yellow]"
            )

        # Run the server
        uvicorn.run(
            app,
            host=host,
            port=port,
            log_level="info",
        )

    except ImportError:
        console.print("\n[red]Error:[/red] Missing server dependencies (uvicorn, fastapi).")
        console.print("Install with: pip install 'chaoscypher-cli[server]'")
        console.print("\n[dim]Or use the full Cortex server: pip install chaoscypher-cortex[/dim]")
        sys.exit(1)
