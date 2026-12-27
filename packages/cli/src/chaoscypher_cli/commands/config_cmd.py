# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Config command - View and manage Chaos Cypher configuration.

Operates on the unified ``settings.yaml`` (engine + client config) via the
shared ``ConfigManager`` — the same validated write path the web settings
PATCH endpoint uses. The legacy client-only ``cli.yaml`` was retired in the
2026-06 config unification.

Example:
    chaoscypher config show
    chaoscypher config get llm.chat_provider
    chaoscypher config set lexicon.timeout 60
    chaoscypher config edit
    chaoscypher config path
"""

import json
import os
import subprocess
import sys
from typing import Any

import click
from rich.markup import escape
from rich.tree import Tree

from chaoscypher_cli import engine_config
from chaoscypher_cli.utils.console import CommandConsole, print_caught_error


console = CommandConsole()


@click.group()
def config() -> None:
    """View and manage Chaos Cypher configuration.

    Configuration is stored as YAML in the data directory:
    <data_dir>/settings.yaml

    The location follows CHAOSCYPHER_DATA_DIR (default: the platform user
    data directory). An environment variable named CHAOSCYPHER_SECTION__KEY,
    such as CHAOSCYPHER_LLM__CHAT_PROVIDER, takes precedence over the file.
    CHAOSCYPHER_LLM_PROVIDER and the providers' own variables, such as
    OPENAI_API_KEY, only apply when the file does not set the value.

    The active database is managed separately — use
    `chaoscypher db switch <name>` to change it.
    """


def _masked_settings_dict() -> dict[str, Any]:
    """Return the current engine settings as a JSON-safe, secret-masked dict.

    ``mask_settings_dict`` mutates in place, so we feed it a fresh
    ``model_dump(mode="json")`` copy (which also unwraps Paths/SecretStr to
    plain strings) rather than the live Settings model.
    """
    from chaoscypher_core.app_config import get_settings, mask_settings_dict

    return mask_settings_dict(get_settings().model_dump(mode="json"))


def _settings_file_footer() -> None:
    """Print the settings.yaml location + exists/defaults status."""
    settings_path = engine_config.settings_yaml_path()
    console.print(f"\n[dim]Config file: {escape(str(settings_path))}[/dim]")
    if settings_path.exists():
        console.print("[dim]Status: exists[/dim]")
    else:
        console.print("[dim]Status: using defaults (no file)[/dim]")


@config.command("show")
@click.option(
    "--format",
    "-f",
    "output_format",
    default="tree",
    type=click.Choice(["tree", "json", "yaml"]),
    help="Output format",
)
def show_config(output_format: str) -> None:
    """Show current configuration.

    Displays the effective settings (code defaults + settings.yaml +
    environment overrides). Secret-bearing fields are masked.

    Example:
        chaoscypher config show
        chaoscypher config show --format json
    """
    try:
        masked = _masked_settings_dict()

        # JSON/YAML go through click.echo (plain): Rich would interpret the
        # ``[...]`` brackets as console markup and soft-wrap long lines,
        # corrupting machine-readable output.
        if output_format == "json":
            click.echo(json.dumps(masked, indent=2))

        elif output_format == "yaml":
            try:
                import yaml

                click.echo(yaml.dump(masked, default_flow_style=False, sort_keys=False))
            except ImportError:
                console.print("[yellow]YAML output requires PyYAML. Using JSON.[/yellow]")
                click.echo(json.dumps(masked, indent=2))

        else:  # tree format
            tree = Tree("[bold cyan]Configuration[/bold cyan]")

            # Lexicon settings (client + Cortex-shared)
            lexicon = masked.get("lexicon", {})
            lex_node = tree.add("[bold]lexicon[/bold]")
            lex_node.add(f"url: {lexicon.get('url')}")
            lex_node.add(f"timeout: {lexicon.get('timeout')}")
            lex_node.add(f"max_retries: {lexicon.get('max_retries')}")
            lex_node.add(f"token: {lexicon.get('token') or 'not set'}")

            # LLM and embedding engine config.
            llm = masked.get("llm", {})
            llm_node = tree.add("[bold]llm[/bold]")
            llm_node.add(f"chat_provider: {llm.get('chat_provider')}")

            embedding = masked.get("embedding", {})
            emb_node = tree.add("[bold]embedding[/bold]")
            emb_node.add(f"provider: {embedding.get('provider')}")
            emb_node.add(f"model: {embedding.get('model')}")

            # Resolved filesystem paths.
            paths = masked.get("paths", {})
            paths_node = tree.add("[bold]paths[/bold]")
            paths_node.add(f"data_dir: {paths.get('data_dir')}")
            paths_node.add(f"config_dir: {paths.get('config_dir')}")
            paths_node.add(f"cache_dir: {paths.get('cache_dir')}")

            # Active database (managed via `db switch`)
            tree.add(f"[bold]current_database[/bold]: {masked.get('current_database')}")

            console.print(tree)
            _settings_file_footer()

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)


@config.command("get")
@click.argument("key")
def get_value(key: str) -> None:
    """Get a specific configuration value.

    KEY is a dot-separated path like 'llm.chat_provider' or 'lexicon.timeout'.
    Secret-bearing fields are masked ('configured' / 'not set').

    Example:
        chaoscypher config get llm.chat_provider
        chaoscypher config get paths.data_dir
    """
    from chaoscypher_core.app_config import is_secret_path

    try:
        value = _get_nested_value(_masked_settings_dict(), key)

        if value is None:
            # Distinguish "unset secret" from "unknown key": a masked secret
            # path resolves to None too, but those keys are real fields.
            if is_secret_path(key):
                console.print("not set")
                return
            console.print(f"[red]Key not found:[/red] {escape(key)}")
            sys.exit(1)

        if isinstance(value, (dict, list)):
            click.echo(json.dumps(value, indent=2))
        else:
            click.echo(str(value))

    except SystemExit:
        raise
    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)


@config.command("set")
@click.argument("key")
@click.argument("value")
def set_value(key: str, value: str) -> None:
    """Set a configuration value.

    KEY is a dot-separated path like 'lexicon.timeout' or 'llm.chat_provider'.
    VALUE is the new value to set. The change is validated against the
    settings schema and written atomically to settings.yaml.

    List-typed settings (e.g. security.allowed_hosts) accept a JSON list or
    a simple comma-separated list; scalar settings parse exactly as before.

    The active database is managed separately — use
    `chaoscypher db switch <name>` instead of setting current_database.

    Example:
        chaoscypher config set lexicon.timeout 60
        chaoscypher config set llm.chat_provider ollama
        chaoscypher config set security.allowed_hosts '["a.example","b.example"]'
        chaoscypher config set security.allowed_hosts a.example,b.example
    """
    if key == "current_database":
        raise click.ClickException(
            "current_database is managed by `chaoscypher db switch <name>` "
            "(which validates the database exists)."
        )

    from chaoscypher_core.app_config import (
        get_config_manager,
        is_secret_path,
        without_retired_keys,
    )
    from chaoscypher_core.exceptions import ChaosCypherException

    # A secret is text whatever it looks like: a digits-only password is no number.
    parsed = (
        value if is_secret_path(key) else _parse_value(value, list_typed=_is_list_typed_field(key))
    )
    nested: dict[str, Any] = {}
    _set_nested_value(nested, key, parsed)

    # The manager leaves a retired key out without an error; here it is what was asked for.
    _, retired = without_retired_keys(nested)
    if retired:
        message = f"No longer a setting: {', '.join(retired)}. Nothing was saved."
        raise click.ClickException(message)

    try:
        get_config_manager().update_settings(nested)
    except ChaosCypherException as exc:
        message = f"Invalid setting '{key}':\n{exc}"
        raise click.ClickException(message) from exc

    # Never echo a secret back to the terminal/scrollback/CI logs — `config get`
    # masks these same paths, so the write path must not defeat that masking.
    shown = "configured" if is_secret_path(key) else parsed
    console.print(f"[green]Set {escape(key)} = {escape(str(shown))}[/green]")
    console.print(f"[dim]Saved to: {escape(str(engine_config.settings_yaml_path()))}[/dim]")


@config.command("edit")
def edit_config() -> None:
    """Open the configuration file in an editor.

    Uses $EDITOR / $VISUAL, falling back to 'notepad' (Windows) or 'nano'.
    Creates settings.yaml from defaults if it doesn't exist yet. After the
    editor closes, the file is re-validated so syntax/value errors surface
    immediately.

    Example:
        chaoscypher config edit
    """
    from chaoscypher_core.app_config import get_config_manager
    from chaoscypher_core.app_config.stop_window import stop_window_warnings

    settings_path = engine_config.settings_yaml_path()

    try:
        # ConfigManager() creates a minimal default settings.yaml when the
        # file is missing — use it instead of hand-rolling a template that
        # could drift from the real schema.
        manager = get_config_manager()
        if not settings_path.exists():
            manager.load_settings()
            console.print(f"[green]Created config file:[/green] {escape(str(settings_path))}")

        editor = os.environ.get("EDITOR", os.environ.get("VISUAL"))
        if not editor:
            editor = "notepad" if sys.platform == "win32" else "nano"

        console.print(f"[dim]Opening {escape(str(settings_path))} with {escape(editor)}...[/dim]")
        subprocess.run([editor, str(settings_path)], check=True)

    except subprocess.CalledProcessError:
        console.print("[yellow]Editor closed without saving[/yellow]")
        return
    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)

    # Surface parse/validation errors introduced by the edit right away.
    try:
        manager.invalidate_cache()
        stop_warnings = stop_window_warnings(manager.load_settings().shutdown)
    except Exception as e:
        print_caught_error(e, label="Saved, but the file no longer parses", console=console)
        sys.exit(1)

    for warning in stop_warnings:
        console.print(f"[yellow]Warning:[/yellow] {escape(str(warning))}")
    console.print("[green]Configuration saved.[/green]")


@config.command("path")
def show_path() -> None:
    """Show the configuration file path.

    Example:
        chaoscypher config path
    """
    settings_path = engine_config.settings_yaml_path()
    # Plain echo: a long tmp/data path would otherwise be soft-wrapped by Rich.
    click.echo(str(settings_path))

    if settings_path.exists():
        console.print("[dim]Status: exists[/dim]")
    else:
        console.print("[dim]Status: not created yet[/dim]")


@config.command("reset")
@click.option("--force", "-f", is_flag=True, help="Skip confirmation")
def reset_config(force: bool) -> None:
    """Reset configuration to defaults.

    Removes operator overrides from settings.yaml, restoring code defaults. Who can
    reach the installation (chaoscypher network-access) stays as it is.

    Example:
        chaoscypher config reset
        chaoscypher config reset --force
    """
    settings_path = engine_config.settings_yaml_path()

    if not force:
        from rich.prompt import Confirm

        if not Confirm.ask(f"Reset {escape(str(settings_path))} to defaults?", default=False):
            console.print("[yellow]Cancelled.[/yellow]")
            return

    try:
        from chaoscypher_core.app_config import get_config_manager, reload_settings

        get_config_manager().reset_to_defaults()
        # Resync the module-global singleton (reset_to_defaults only updates the
        # manager's own cache) so a later read in the same process isn't stale.
        reload_settings()
    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)

    console.print("[green]Configuration reset to defaults.[/green]")
    console.print(f"[dim]Settings file: {escape(str(settings_path))}[/dim]")


# =============================================================================
# Helper Functions
# =============================================================================


def _get_nested_value(data: dict[str, Any], key: str) -> Any:
    """Get a nested value from a dictionary using dot notation."""
    keys = key.split(".")
    value: Any = data

    for k in keys:
        if isinstance(value, dict) and k in value:
            value = value[k]
        else:
            return None

    return value


def _set_nested_value(data: dict[str, Any], key: str, value: Any) -> None:
    """Set a nested value in a dictionary using dot notation."""
    keys = key.split(".")

    for k in keys[:-1]:
        if k not in data:
            data[k] = {}
        data = data[k]

    data[keys[-1]] = value


def _annotation_is_list(annotation: Any) -> bool:
    """True if a Pydantic field annotation is (or unions to) a list type."""
    import types
    import typing as t

    origin = t.get_origin(annotation)
    if origin is list or annotation is list:
        return True
    if origin in (t.Union, types.UnionType):
        return any(_annotation_is_list(arg) for arg in t.get_args(annotation))
    return False


def _is_list_typed_field(key: str) -> bool:
    """True if the dotted settings path resolves to a list-typed field.

    Unknown paths return False — the value then parses as a scalar and the
    schema validation in ``update_settings`` reports the bad key.
    """
    from pydantic import BaseModel

    from chaoscypher_core.app_config import Settings

    model: type[BaseModel] = Settings
    parts = key.split(".")
    for i, part in enumerate(parts):
        field = model.model_fields.get(part)
        if field is None:
            return False
        annotation = field.annotation
        if i == len(parts) - 1:
            return _annotation_is_list(annotation)
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            return False
        model = annotation
    return False


def _parse_list_value(value: str) -> list[Any]:
    """Parse a list-typed value: JSON list when it looks like one, else comma-split."""
    stripped = value.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            msg = f"Invalid JSON list: {exc}"
            raise click.ClickException(msg) from exc
        if not isinstance(parsed, list):
            msg = f"Expected a JSON list, got {type(parsed).__name__}"
            raise click.ClickException(msg)
        return parsed
    return [item.strip() for item in value.split(",") if item.strip()]


def _parse_value(value: str, *, list_typed: bool = False) -> bool | int | float | str | list[Any]:
    """Parse a string value to the appropriate type.

    Scalars parse exactly as they always have. When ``list_typed`` is True
    (the target settings field is a list), the value is parsed as a JSON
    list when it looks like one, else split on commas — so both
    ``'["a.example","b.example"]'`` and ``a.example,b.example`` work.
    """
    if list_typed:
        return _parse_list_value(value)

    # Boolean
    if value.lower() in ("true", "yes", "on"):
        return True
    if value.lower() in ("false", "no", "off"):
        return False

    # Integer
    try:
        return int(value)
    except ValueError:
        pass

    # Float
    try:
        return float(value)
    except ValueError:
        pass

    # String
    return value
