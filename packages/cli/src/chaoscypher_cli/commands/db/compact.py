# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Compact command - rewrite a database file without its free space."""

from __future__ import annotations

import sqlite3
import sys

import click
from rich.console import Console

from chaoscypher_cli.commands.db.list import format_size, get_databases_dir
from chaoscypher_cli.context import get_database_name
from chaoscypher_cli.utils.console import print_error
from chaoscypher_core.adapters.sqlite.erasure import Compaction, erase_free_space
from chaoscypher_core.exceptions import ValidationError


console = Console()

_FAILED = {
    Compaction.NO_ROOM: "Not enough free disk space: compacting needs about 2.4 times the file's size.",
    Compaction.BUSY: "Another process is using the database. Stop it, then run this again.",
    Compaction.READ_ELSEWHERE: (
        "The file is rewritten, but another program is still reading the old copy. Close the "
        "other program that is using the database; the old copy goes when Chaos Cypher next "
        "opens it."
    ),
}


@click.command()
@click.argument("name", required=False)
def compact(name: str | None) -> None:
    """Rewrite a database file without its free space.

    Erases what older versions left in the file after a delete, and makes the
    file smaller. Other processes cannot write while it runs; a large database
    takes minutes. Stopping it part way is safe.

    \b
    Example:
        chaoscypher db compact
        chaoscypher db compact my-project
    """  # noqa: D301  -- Click \x08 paragraph escape, intentional non-raw docstring.
    from chaoscypher_core.adapters.sqlite.engine import get_db_path

    databases = get_databases_dir()
    name = name or get_database_name()
    try:
        db_path = get_db_path(name, str(databases.parent), databases.name)
    except ValidationError as error:
        print_error(error.message, console=console)
        sys.exit(1)
    if not db_path.is_file():
        print_error(f"Database not found: {name}", console=console)
        sys.exit(1)

    before = db_path.stat().st_size
    console.print(f"Compacting {name} ({format_size(before)})...")
    try:
        result = erase_free_space(db_path)
    except sqlite3.OperationalError as error:
        print_error(f"The database was left as it was: {error}", console=console)
        sys.exit(1)
    if result is not Compaction.DONE:
        print_error(_FAILED[result], console=console)
        sys.exit(1)
    console.print(
        f"[green]Done.[/green] {format_size(before)} -> {format_size(db_path.stat().st_size)}"
    )
