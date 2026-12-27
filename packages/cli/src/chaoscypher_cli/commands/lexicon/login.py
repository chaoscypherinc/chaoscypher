# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Login/Logout commands - Authenticate with Lexicon Hub.

Handles authentication flow using OAuth Device Authorization (RFC 8628).
This allows users to authenticate via browser without entering credentials
in the terminal.

Example:
    chaoscypher lexicon login              # Device flow (opens browser)
    chaoscypher lexicon login --token xxx  # Direct token auth (for CI/automation)
    chaoscypher lexicon logout
    chaoscypher lexicon whoami
"""

from __future__ import annotations

import asyncio
import json
import sys
import webbrowser

import click
import structlog
from pydantic import SecretStr
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.spinner import Spinner
from rich.text import Text

from chaoscypher_cli.engine_config import settings_yaml_path
from chaoscypher_cli.utils.console import get_console, print_error, print_success
from chaoscypher_cli.utils.paths import get_config_dir
from chaoscypher_core.exceptions import ChaosCypherException, ExternalServiceError
from chaoscypher_core.services.lexicon import (
    AuthConfig,
    DeviceCodeResponse,
    LexiconAuthConfig,
    LexiconClient,
    LexiconClientError,
    LexiconService,
    SettingsLexiconStorage,
    environment_token_note,
    refuse_plain_http,
    stored_lexicon_settings,
)
from chaoscypher_core.settings import PUBLIC_LEXICON_URL, hub_address, same_hub


logger = structlog.get_logger(__name__)

# Sign-in files of earlier versions, in the config directory. auth.json (up to 0.8) is
# taken over into settings.yaml; the older credentials.json is never read.
_OLD_SIGN_IN_FILE = "auth.json"
_STALE_FILES = (_OLD_SIGN_IN_FILE, "credentials.json")


def _get_storage() -> SettingsLexiconStorage:
    """The sign-in in settings.yaml, after taking over the one of an earlier version."""
    storage = SettingsLexiconStorage()
    _take_over_old_sign_in(storage)
    return storage


def _take_over_old_sign_in(storage: SettingsLexiconStorage) -> None:
    """Move an ``auth.json`` into the settings, and delete it.

    Not when the settings name a hub of their own that is another one: the sign-in
    would change the hub for the web app too. The file stays, and ``whoami`` says so.
    """
    old_file = get_config_dir() / _OLD_SIGN_IN_FILE
    if not old_file.exists():
        return
    lexicon = stored_lexicon_settings()
    try:
        if not lexicon.token_is_for_this_hub:
            old = json.loads(old_file.read_text(encoding="utf-8"))
            if old.get("token"):
                hub = old.get("lexicon_url") or lexicon.url
                if not same_hub(hub, lexicon.url) and not same_hub(lexicon.url, PUBLIC_LEXICON_URL):
                    return
                storage.save_credentials(
                    hub,
                    LexiconAuthConfig(
                        token=old["token"],
                        refresh_token=old.get("refresh_token"),
                        expires_at=old.get("expires_at"),
                        username=old.get("username"),
                    ),
                )
        old_file.unlink()
    except (OSError, ValueError, AttributeError, ChaosCypherException) as exc:
        # Not read or not saved: the file stays, for the next command or a new login.
        logger.warning("lexicon_old_sign_in_not_taken_over", error_type=type(exc).__name__)


def _to_storage_config(auth: AuthConfig) -> LexiconAuthConfig:
    """Adapt the client AuthConfig dataclass to the storage's Pydantic config."""
    return LexiconAuthConfig(
        token=SecretStr(auth.token) if auth.token else None,
        refresh_token=SecretStr(auth.refresh_token) if auth.refresh_token else None,
        expires_at=auth.expires_at,
        username=auth.username,
    )


def get_auth_config() -> AuthConfig | None:
    """The stored sign-in, for ``LexiconClient``.

    Returns:
        AuthConfig, or None if not logged in or the login has expired.
    """
    creds = _get_storage().load_credentials()
    if creds is None or creds.token is None or creds.is_expired:
        return None
    return AuthConfig(
        token=creds.token.get_secret_value(),
        refresh_token=(creds.refresh_token.get_secret_value() if creds.refresh_token else None),
        expires_at=creds.expires_at,
        username=creds.username,
        hub=creds.signed_in_hub,
    )


def get_lexicon_url() -> str:
    """The hub address in the settings (``LEXICON_URL`` comes first)."""
    return _get_storage().get_lexicon_url()


def why_not_signed_in() -> str:
    """What to tell a person when ``get_auth_config`` gave nothing."""
    creds = _get_storage().load_credentials()
    return "Your login has expired" if creds and creds.is_expired else "Not logged in"


def _warn_if_stale_credentials() -> None:
    """Name the sign-in files of earlier versions that are still there and not used."""
    for name in _STALE_FILES:
        if (get_config_dir() / name).exists():
            get_console().print(
                f"[yellow]Note:[/yellow] {name} of an earlier version is not used; run "
                "[cyan]chaoscypher lexicon login[/cyan] again, then delete the old file.",
                soft_wrap=True,
            )


def _say_signed_in(storage: SettingsLexiconStorage, lexicon_url: str, auth: AuthConfig) -> None:
    """Store a new sign-in and say where it went."""
    storage.save_credentials(lexicon_url, _to_storage_config(auth))
    console = get_console()
    print_success(f"Logged in as {auth.username}")
    console.print(f"  [dim]Lexicon:[/dim] {lexicon_url}")
    console.print(f"  [dim]Credentials saved to:[/dim] {settings_yaml_path()}", soft_wrap=True)
    in_use = storage.get_lexicon_url()
    if not same_hub(in_use, lexicon_url):
        console.print(
            f"[yellow]Note:[/yellow] LEXICON_URL still points to {in_use}, so this login is "
            "not used until you change it.",
            soft_wrap=True,
        )
    elif note := environment_token_note(storage, auth.token or ""):
        console.print(f"[yellow]Note:[/yellow] {note}", soft_wrap=True)


async def _device_auth_flow(hub: str, no_browser: bool) -> AuthConfig:
    """Execute device authorization flow.

    Args:
        hub: Hub URL.
        no_browser: If True, don't auto-open browser.

    Returns:
        AuthConfig with tokens.

    Raises:
        LexiconClientError: On authentication failure.
    """
    console = get_console()

    async with LexiconClient(base_url=hub) as client:
        # Step 1: Request device code
        device: DeviceCodeResponse = await client.request_device_code()

        # Step 2: Display verification info
        verification_url = device.verification_uri_complete or device.verification_uri

        panel_content = Text()
        panel_content.append("\n")
        panel_content.append("To authenticate, visit:\n\n", style="dim")
        panel_content.append(f"  {verification_url}\n\n", style="bold cyan underline")

        if not device.verification_uri_complete:
            panel_content.append("And enter this code:\n\n", style="dim")
            panel_content.append(f"  {device.user_code}\n\n", style="bold yellow")

        panel_content.append(f"Code expires in {device.expires_in // 60} minutes.\n", style="dim")

        console.print(
            Panel(
                panel_content,
                title="[bold]Browser Authentication[/bold]",
                border_style="cyan",
            )
        )

        # Step 3: Optionally open browser
        if not no_browser:
            try:
                if Confirm.ask("\nOpen browser automatically?", default=True):
                    webbrowser.open(verification_url)
                    console.print("[dim]Browser opened. Complete authentication there.[/dim]\n")
            except Exception:
                console.print("[dim]Could not open browser. Please visit the URL manually.[/dim]\n")

        # Step 4: Poll for token with spinner
        console.print()

        with Live(
            Spinner("dots", text="Waiting for browser authentication..."),
            console=console,
            refresh_per_second=4,
        ):
            return await client.poll_device_token(
                device.device_code,
                timeout=float(device.expires_in),
                interval=float(device.interval),
            )


@click.command()
@click.option(
    "--url",
    "-u",
    default=None,
    help="Lexicon URL (default: read from settings.lexicon.url)",
)
@click.option("--token", "-t", help="API token (skips interactive auth, for CI/automation)")
@click.option("--no-browser", is_flag=True, help="Don't auto-open browser")
def login(url: str | None, token: str | None, no_browser: bool) -> None:
    """Authenticate with the Lexicon Hub.

    Uses OAuth Device Authorization flow by default - opens a browser
    for secure authentication without entering credentials in terminal.

    For CI/automation, use --token to provide an API token directly.

    Example:
        chaoscypher lexicon login                    # Browser auth (recommended)
        chaoscypher lexicon login --no-browser       # Manual URL copy
        chaoscypher lexicon login --token ghp_xxxxx  # Token auth (CI/automation)
    """
    console = get_console()
    console.print("[bold cyan]Lexicon Login[/bold cyan]\n")

    storage = _get_storage()

    # Use provided URL or get from environment/default
    lexicon_url = url or get_lexicon_url()
    if hub_address(lexicon_url) is None:
        print_error(f"Not an http(s) address: {lexicon_url}")
        sys.exit(1)
    try:
        refuse_plain_http(lexicon_url)
    except LexiconClientError as e:
        print_error(e.message)
        sys.exit(1)

    # Token auth (for CI/automation)
    if token:
        # Get username if token provided
        username = Prompt.ask("Username (for display)")
        _say_signed_in(storage, lexicon_url, AuthConfig(token=token, username=username))
        return

    # Device authorization flow (default, recommended)
    try:
        auth = asyncio.run(_device_auth_flow(lexicon_url, no_browser))
        _say_signed_in(storage, lexicon_url, auth)

        # Show available commands
        console.print("\n[dim]You can now use:[/dim]")
        console.print("  chaoscypher pull <package>           - Download packages")
        console.print("  chaoscypher push <file.ccx>          - Upload a package")
        console.print("  chaoscypher lexicon search <query>   - Search packages")

    except LexiconClientError as e:
        if e.status_code == 408:
            print_error("Authentication timed out. Please try again.")
        elif e.status_code == 403:
            print_error("Authentication was denied.")
        elif e.status_code == 410:
            print_error("Device code expired. Please try again.")
        else:
            print_error(f"Authentication failed: {e}")
        sys.exit(1)
    except ExternalServiceError as e:
        # LexiconClient wraps httpx.ConnectError into ExternalServiceError when
        # the hub isn't reachable — turn it into a one-line operator hint
        # instead of a raw traceback.
        print_error(f"Cannot reach Lexicon Hub at {lexicon_url}: {e}")
        console.print(
            "  [dim]Set LEXICON_URL or run a local hub. "
            "Check connectivity with [cyan]curl -I "
            f"{lexicon_url}[/cyan].[/dim]",
        )
        sys.exit(1)
    except KeyboardInterrupt:
        console.print("\n[yellow]Authentication cancelled.[/yellow]")
        sys.exit(1)


@click.command()
def logout() -> None:
    """Clear authentication credentials.

    Removes the login from the settings, for the web app on the same data
    directory too. The hub itself is not told.

    Example:
        chaoscypher lexicon logout
    """
    console = get_console()
    storage = _get_storage()
    stored = stored_lexicon_settings()

    if stored.token is not None:
        answer = LexiconService(storage).logout()
        if not answer.success:
            print_error(answer.message)
            sys.exit(1)
        print_success(f"Logged out ({stored.username or 'unknown'})")
        console.print(
            f"  [dim]Credentials removed from:[/dim] {settings_yaml_path()}", soft_wrap=True
        )
    else:
        console.print("[dim]Not logged in.[/dim]")
        _warn_if_stale_credentials()


@click.command()
def whoami() -> None:
    """Show current authentication status.

    Example:
        chaoscypher lexicon whoami
    """
    console = get_console()
    storage = _get_storage()
    creds = storage.load_credentials()

    if creds is not None and creds.is_expired:
        console.print(f"[yellow]Your login as {creds.username} has expired.[/yellow]")
        console.print("\nUse 'chaoscypher lexicon login' to log in again.")
    elif creds is not None:
        console.print(f"[green]Logged in as:[/green] {creds.username}")
        console.print(f"  [dim]Lexicon:[/dim] {storage.get_lexicon_url()}")
        if note := LexiconService(storage).get_auth_status().note:
            console.print(f"[yellow]Note:[/yellow] {note}", soft_wrap=True)
    else:
        console.print("[dim]Not logged in.[/dim]")
        console.print("\nUse 'chaoscypher lexicon login' to authenticate.")
        _warn_if_stale_credentials()
