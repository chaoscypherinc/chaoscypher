# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Remove command - Remove local packages."""

from __future__ import annotations

import sys
from pathlib import PureWindowsPath

import click
from rich.console import Console
from rich.prompt import Confirm

from chaoscypher_cli.utils.console import print_caught_error
from chaoscypher_cli.utils.packages import PACKAGE_SUFFIX, installed_files, package_filename
from chaoscypher_cli.utils.paths import get_packages_dir


console = Console()


def _is_unsafe_name(value: str) -> bool:
    """Return True if a user-supplied name could escape the packages directory.

    Legitimate names are ``packagename``, ``packagename.ccx``, or
    ``user/packagename`` — anything with backslashes, drive letters, absolute
    paths, or ``.``/``..``/empty segments would let ``remove`` resolve (and
    offer to delete) paths outside the packages directory.
    """
    if "\\" in value:
        return True
    # Drive letters ("C:...") and absolute paths; PureWindowsPath also treats
    # POSIX-style "/abs" as anchored, so this covers both platforms.
    pure = PureWindowsPath(value)
    if pure.drive or pure.is_absolute() or value.startswith("/"):
        return True
    return any(part in ("", ".", "..") for part in value.split("/"))


@click.command()
@click.argument("package")
@click.option("--version", "-v", help="Specific version to remove")
@click.option("--all", "remove_all", is_flag=True, help="Remove every installed version")
@click.option("--force", "-f", is_flag=True, help="Skip confirmation")
def remove(package: str, version: str | None, remove_all: bool, force: bool) -> None:
    """Remove a locally installed package.

    PACKAGE is user/packagename, or a name as `lexicon list` shows it. When
    several versions are installed, choose one with --version or pass --all.

    Example:
        chaoscypher lexicon remove john/medical-ontology
        chaoscypher lexicon remove john/medical-ontology --version 1.2.0
        chaoscypher lexicon remove my-package --all
        chaoscypher lexicon remove my-package --force
    """
    # Validate user-supplied names BEFORE any filesystem operation so a name
    # like "..\\..\\x" can never resolve outside the packages dir.
    if _is_unsafe_name(package):
        console.print(f"[red]Invalid package name:[/red] {package}")
        console.print(
            "Package names must look like 'packagename' or 'user/packagename' "
            "(no absolute paths, drive letters, backslashes, or '..')."
        )
        sys.exit(1)
    if version is not None and _is_unsafe_name(version):
        console.print(f"[red]Invalid version:[/red] {version}")
        console.print("Versions must be plain names (no path separators or '..').")
        sys.exit(1)

    if version and (remove_all or package.lower().endswith(PACKAGE_SUFFIX)):
        console.print("[red]--version needs a package name, and cannot be used with --all.[/red]")
        sys.exit(1)

    try:
        packages_dir = get_packages_dir()
        installed = installed_files(package, packages_dir)
        pinned = packages_dir / package_filename(package, version) if version else None
        if not installed and not (pinned and pinned.is_file()):
            console.print(f"[red]Package not found:[/red] {package}")
            console.print("\nUse 'chaoscypher lexicon list' to see installed packages.")
            sys.exit(1)

        if pinned:
            to_remove = [pinned] if pinned.is_file() else []
            if not to_remove:
                console.print(f"[red]Version not found:[/red] {version}")
        elif remove_all or len(installed) == 1:
            to_remove = installed
        else:
            to_remove = []
            console.print(f"[red]{package} has {len(installed)} installed files.[/red]")
            console.print("Pass --version, --all, or one of the file names below.")
        if not to_remove:
            for path in installed:
                console.print(f"  [dim]→[/dim] {path.name}")
            sys.exit(1)

        # Show what will be removed
        console.print(f"[cyan]Package to remove:[/cyan] {package}")
        for path in to_remove:
            console.print(f"  [dim]→[/dim] {path}", soft_wrap=True)

        if not force:
            if not Confirm.ask("\nAre you sure you want to remove?", default=False):
                console.print("[yellow]Cancelled.[/yellow]")
                return

        # Remove packages
        for path in to_remove:
            path.unlink()

        console.print("[green]✓ Package removed successfully[/green]")

    except Exception as e:
        print_caught_error(e, console=console)
        sys.exit(1)
