# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Chaos Cypher Backend - Vertical Slice Architecture.

Thin entrypoint: configures logging, constructs the FastAPI app via the
factory, and exposes the Click CLI. The heavy lifting lives in sibling
modules (``boot``, ``shutdown``, ``lifespan``, ``middleware``, ``app_factory``).

Usage:
    cc-cortex start
    cc-cortex start --port 9000
    cc-cortex start --reload
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import click
import structlog
import uvicorn

from chaoscypher_cortex.app_factory import create_app

# Boot import runs configure_logging() as a side effect — must be first so
# every subsequent logger in the package is created against the configured
# structlog processors.
from chaoscypher_cortex.boot import _SCHEMA_ONLY


if TYPE_CHECKING:
    from chaoscypher_core.app_config import Settings

logger = structlog.get_logger(__name__)


# Module-level app for uvicorn/supervisord entrypoints that reference
# ``chaoscypher_cortex.main:app`` as an import string. Schema-only
# construction used by the Dockerfile types-builder stage.
app = create_app(schema_only=_SCHEMA_ONLY)


# ============================================================================
# CLI Interface
# ============================================================================


class _HealthCheckFilter(logging.Filter):
    """Filter out health check requests from Uvicorn access logs.

    Suppresses both the liveness probe (GET /health) and the readiness
    probe (GET /api/v1/health) which fire every 30s from Docker.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Drop access-log records whose message references /health."""
        message = record.getMessage()
        return "/health" not in message


@click.group()
def cli() -> None:
    """Chaos Cypher Cortex - Full-featured backend API."""


@cli.command()
@click.option(
    "--host",
    default=None,
    help="Address to listen on (default: what setup answered about network access)",
)
@click.option("--port", default=None, type=int, help="Port to bind to (default: from settings)")
@click.option("--reload", is_flag=True, help="Enable auto-reload")
def start(host: str | None, port: int | None, reload: bool) -> None:
    """Start Cortex API server.

    Examples:
        cc-cortex start                    # Start on default port
        cc-cortex start --port 9000        # Custom port
        cc-cortex start --reload           # Auto-reload for development
    """
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.app_config.stop_window import shutdown_in_use

    settings = get_settings()
    port = port or settings.ports.web_ui_api
    host = _listen_on(host, settings)

    logger.info(
        "cortex_cli_starting",
        host=host,
        port=port,
        reload=reload,
    )

    from chaoscypher_core.database.engine import init_database
    from chaoscypher_core.exceptions import UnsupportedDatabaseLineageError

    logger.info("initializing_database", database_name=settings.current_database)
    try:
        init_database(
            settings.current_database,
            data_dir=settings.paths.data_dir,
            databases_subdir=settings.paths.databases_subdir,
            app_db_filename=settings.paths.app_db_filename,
            strict_schema_drift=settings.database.strict_schema_drift,
        )
    except UnsupportedDatabaseLineageError as exc:
        # Terminal, operator-actionable condition: the database is from a
        # migration lineage this build cannot upgrade. Print the guidance and
        # exit cleanly — a traceback here would bury the one paragraph the
        # operator needs, and starting uvicorn against an unusable schema
        # would only crash later with a less useful error.
        logger.error(  # noqa: TRY400 — the traceback is noise; the message is the point
            "cortex_unsupported_database_lineage",
            database_name=settings.current_database,
            revision=exc.revision,
        )
        click.echo(f"\nChaosCypher cannot start.\n\n{exc.message}\n", err=True)
        raise SystemExit(1) from exc

    # Suppress /health access log spam (fires every 30s from Docker healthcheck)
    logging.getLogger("uvicorn.access").addFilter(_HealthCheckFilter())

    # Workers and reload are mutually exclusive in uvicorn
    workers = settings.services.uvicorn_workers if not reload else 1

    uvicorn.run(
        "chaoscypher_cortex.main:app",
        host=host,
        port=port,
        reload=reload,
        log_level="info",
        workers=workers,
        server_header=False,
        # Without a limit an open stream (a browser tab on the progress feed) holds the
        # shutdown until the container is killed, and the lifespan cleanup never runs.
        timeout_graceful_shutdown=shutdown_in_use(settings.shutdown).cortex_shutdown_grace_seconds,
    )


def _listen_on(named: str | None, settings: Settings) -> str:
    """The address to listen on: the named one, else what the network-access setting says."""
    from chaoscypher_core.services.local_auth import CredentialsFile
    from chaoscypher_core.utils.network_access import (
        ALL_ADDRESSES,
        LOOPBACK_BIND,
        NetworkAccess,
        bind_address,
        in_container,
        is_loopback,
    )

    access = settings.security.network_access
    if named is not None:
        if access is NetworkAccess.THIS_COMPUTER and not is_loopback(named) and not in_container():
            click.echo(
                f"Note: listening on {named}, but only this computer is let in. "
                "Change that with: cc-cortex network-access home-network",
                err=True,
            )
        return named
    if in_container():
        return ALL_ADDRESSES  # the published port decides, and this must be reachable by it
    if settings.dev_mode and access is NetworkAccess.HOME_NETWORK:
        click.echo(
            "Note: DEV_MODE switches the sign-in check off, so only this computer can reach "
            "the server. Name an address with --host to change that.",
            err=True,
        )
        return LOOPBACK_BIND
    account = CredentialsFile(settings.local_auth.credentials_path)
    return bind_address(access, account_exists=account.is_initialized())


@cli.command("setup-code")
def setup_code() -> None:
    """Show the code that lets another device create the account."""
    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.services.local_auth import SETUP_CODE_ENV, CredentialsFile, SetupCode

    path = get_settings().local_auth.credentials_path
    if CredentialsFile(path).is_initialized():
        click.echo("The account exists already, so there is no setup code.")
        return
    code = SetupCode(path).read()
    if code is None:
        # Not made here: `docker exec` runs as root, and the server could not read its file.
        click.echo(
            "There is no setup code yet. Open Chaos Cypher in a browser, then run this again. "
            f"If the server was started with {SETUP_CODE_ENV}, that is the code.",
            err=True,
        )
        raise SystemExit(1)
    click.echo(code)


@cli.command("network-access")
@click.argument("who", required=False, type=click.Choice(["this-computer", "home-network"]))
def network_access(who: str | None) -> None:
    """Show or change who may reach this installation.

    The way back for a person who locked out the device they are on.
    """
    from chaoscypher_core.app_config.network_access import run_network_access_command

    raise SystemExit(run_network_access_command(who, click.echo, start_again="the server"))


@cli.command()
def status() -> None:
    """Check Cortex API status."""
    import httpx

    from chaoscypher_core.app_config import get_settings

    settings = get_settings()

    try:
        response = httpx.get(
            f"http://localhost:{settings.ports.web_ui_api}/health",
            timeout=settings.timeouts.health_check,
        )
        if response.status_code == 200:
            click.echo("✓ Cortex is healthy")
            return
    except Exception as e:
        click.echo(f"✗ Cortex is not responding: {e}", err=True)
        raise click.Abort from e

    click.echo("✗ Cortex returned unexpected status", err=True)
    raise click.Abort


if __name__ == "__main__":
    # `python -m chaoscypher_cortex.main start …` is how `chaoscypher serve`
    # and `chaoscypher compose up` launch the server (the `cc-cortex` console
    # script is not guaranteed to be on PATH). Without this guard the module
    # only builds `app` at import time and exits 0 — a server that "started"
    # and was never there.
    cli()
