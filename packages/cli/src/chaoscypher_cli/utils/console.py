# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Console Utilities - Rich console helpers.

Provides reusable console formatting and output utilities.

Example:
    from chaoscypher_cli.utils.console import get_console, print_error

    console = get_console()
    console.print("[green]Success![/green]")

    print_error("something went wrong")
"""

import json
import re
import sys
import unicodedata
from collections.abc import Sequence
from typing import IO

import click
import structlog
from rich.console import Console


_logger = structlog.get_logger(__name__)

_console: Console | None = None

_DATA_FORMATS = {"csv", "json", "yaml"}


class CommandConsole(Console):
    """What a command says to a person: on stderr when the command was asked for data.

    ``--json`` or ``--format json|yaml|csv`` keeps stdout for the data alone, whatever else the
    command has to say ("Searching: ...", "No results found.", an error), so it can be piped into
    ``jq``. Data itself goes through :func:`print_json` and :func:`print_yaml`.
    """

    @property
    def file(self) -> IO[str]:
        """Where this console writes now."""
        return sys.stderr if asked_for_data() else super().file

    @file.setter
    def file(self, new_file: IO[str]) -> None:
        """Rich's own setter."""
        self._file = new_file


def asked_for_data() -> bool:
    """Whether the running command prints data for another program to read."""
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return False
    asked = ctx.params
    return bool(
        asked.get("output_format") in _DATA_FORMATS
        or asked.get("as_json")
        or asked.get("output_json")
    )


FILE_NAMES_SHOWN = 20
"""How many file names :func:`print_names` lists."""

_BLANK_BUT_PRINTABLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
    "\U000e0100-\U000e01ef]"
)
"""Characters nobody sees although ``str.isprintable`` accepts them: fillers, variation selectors."""

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


_ENDS_IN_AN_ESCAPE = re.compile(r"\\(?:u[0-9a-f]{4}|[^u])\Z", re.DOTALL)

_MARKS_ON_A_LETTER = 4
"""Four are enough for the scripts that need them; more can cover what stands beside them."""


def visible_text(text: str) -> str:
    r"""``text`` whole, with every character that hides, covers or moves something as its escape.

    Control characters, line separators, direction marks, zero-width characters,
    unusual spaces and loose combining marks become ``\x1b``, ``\u202e`` and so on.
    Ordinary spaces stay. A backslash is doubled, so a typed ``\u202e`` does not read
    as the real character.

    The web dialog follows the same rule (``visibleText.ts`` in the interface); both
    are tested on one table, ``visibleText.samples.json``.
    """
    return _escape_hidden(text.replace("\\", "\\\\"))


def visible_json(value: object) -> str:
    """``value`` as one line of JSON, whole, written so that nothing in it is hidden."""
    # JSON doubles the backslashes itself.
    return _escape_hidden(json.dumps(value, ensure_ascii=False, default=str))


def _escape_hidden(text: str) -> str:
    """``text``, its backslashes doubled already, with what hides or covers written as escapes.

    A combining mark stays only among the first four on a letter that shows as itself.
    """
    shown: list[str] = []
    room = 0  # how many more marks the last letter may carry
    for at, char in enumerate(text):
        category = unicodedata.category(char)
        blank = not char.isprintable() or _BLANK_BUT_PRINTABLE.match(char) is not None
        if category.startswith("M"):
            hidden = blank or category == "Me" or room == 0
            room = 0 if hidden else room - 1
        else:
            hidden = blank
            on_escape = _ENDS_IN_AN_ESCAPE.search(text, max(at - 5, 0), at + 1)
            letter = category.startswith("L") and not hidden and not on_escape
            room = _MARKS_ON_A_LETTER if letter else 0
        shown.append(char.encode("unicode_escape").decode("ascii") if hidden else char)
    return "".join(shown)


def without_controls(text: str) -> str:
    """``text`` without control characters, line feeds and tabs kept: it cannot steer a terminal."""
    return _CONTROL.sub("", text)


def get_console() -> Console:
    """Get singleton console instance."""
    global _console
    if _console is None:
        _console = CommandConsole()
    return _console


def print_json(payload: str) -> None:
    """Print a pre-serialized JSON string verbatim on stdout.

    Not through Rich: it would wrap the text to 80 columns in a pipe, inside a value too, and
    read ``[bold]``-like text in a value as markup.

    Args:
        payload: An already-serialized JSON document (e.g. ``json.dumps(...)``).
    """
    click.echo(payload)


def print_yaml(data: object) -> None:
    """Print ``data`` as YAML verbatim, with the guarantees of ``print_json``.

    A stored label or property holding ``[bold]``-like text was swallowed as
    Rich markup, and one unbalanced ``[/x]`` raised ``MarkupError``, so a single
    such node made every ``--format yaml`` listing exit 1.

    Args:
        data: Any YAML-serializable value (the same dict the JSON branch dumps).
    """
    import yaml

    click.echo(yaml.dump(data, default_flow_style=False))


def print_unwrapped(message: str) -> None:
    """Print one line of markup output without hard-wrapping it to the width.

    Used for output that must stay on a single logical line even on a narrow,
    non-TTY console (e.g. filesystem paths in ``Location:`` lines, which break
    downstream tooling and look broken to users if split mid-path). Rich style
    markup is still honored; only width-based wrapping is disabled.

    Args:
        message: The (optionally markup-tagged) line to print verbatim.
    """
    get_console().print(message, soft_wrap=True)


def print_error(message: str, *, console: Console | None = None) -> None:
    """Print error message in red, on one line however narrow the console.

    ``soft_wrap`` keeps a long message (a database path, a package name) on one
    logical line: a caller that keeps only the last line of a failed command's
    output must get the whole sentence, not its tail.

    Args:
        message: The message, printed as it is (never read as Rich markup).
        console: Where to print (a command's own console, a stderr one);
            the shared console when None.
    """
    from rich.markup import escape

    (console or get_console()).print(f"[red]Error:[/red] {escape(message)}", soft_wrap=True)


def echo_wait(message: str) -> None:
    """Say on stderr what the command waits for (stdout may be another program's)."""
    click.echo(message, err=True)


def print_file_named(names: Sequence[str], console: Console) -> None:
    """List the documents a package names by their file name; nothing for an empty list."""
    if not names:
        return
    count = f"{len(names)} document{'' if len(names) == 1 else 's'}"
    print_names(
        f"{count} without a title will show as the file name",
        "--no-file-names leaves them out",
        names,
        console,
    )


def print_names(says: str, hint: str, names: Sequence[str], console: Console) -> None:
    """Print ``says (hint):`` and the names under it: the first 20 and how many more."""
    from rich.markup import escape

    console.print(f"[yellow]{says}[/yellow] ({hint}):", soft_wrap=True)
    for name in names[:FILE_NAMES_SHOWN]:
        console.print(f"  • {escape(name)}", soft_wrap=True)
    if len(names) > FILE_NAMES_SHOWN:
        console.print(f"  and {len(names) - FILE_NAMES_SHOWN} more")


def print_caught_error(
    exc: BaseException,
    *,
    label: str | None = "Error",
    console: Console | None = None,
    style: str = "red",
    suffix: str = "",
) -> None:
    """Print an exception a command caught as one line: ``<label>: <error_text(exc)><suffix>``.

    The one way a command prints a caught exception. A database error reads as
    its plain sentence (``error_text``), the line is never hard-wrapped (piped
    output is 80 columns wide, and a caller keeping only the last line must get
    all of it), and only the label is styled: the error text is escaped, so
    brackets in it print as written instead of being read as markup.

    Args:
        exc: The exception.
        label: What failed (``"Error"``, ``"Migration failed"``, ...); None
            prints the error text alone, in ``style``.
        console: Where to print; the shared console when None.
        style: The label's Rich style.
        suffix: Plain text after the error (e.g. what happens next).
    """
    from rich.markup import escape

    text = escape(error_text(exc) + suffix)
    line = (
        f"[{style}]{text}[/{style}]"
        if label is None
        else f"[{style}]{escape(label)}:[/{style}] {text}"
    )
    (console or get_console()).print(line, soft_wrap=True)


def error_text(exc: BaseException) -> str:
    """The text to print for an exception a command caught.

    A database error becomes one plain sentence (through core's
    ``describe_database_error``, the one translator), never SQLAlchemy's
    multi-line message with the SQL statement and its link; anything else
    prints as it always has, ``str(exc)``.
    """
    from chaoscypher_core.database.errors import describe_database_error

    described = describe_database_error(exc)
    if described is None:
        return str(exc)
    # The printed line drops the SQL text and SQLAlchemy's link; the debug log keeps
    # the whole exception so LOG_LEVEL=DEBUG can still recover the failing statement.
    _logger.debug("cli_caught_database_error", error=described, exc_info=exc)
    return described


def print_failure(headline: str, errors: Sequence[str]) -> None:
    """Print a failure, its errors, and end with one plain ``<headline>: <first error>`` line.

    The bullet list is for a person reading the whole output; the closing line is
    for a caller that keeps only the last line (Tsukumo runs ``compose build``
    and keeps just that), so it says what failed on its own, unwrapped and with
    no markup interpretation of the error text.
    """
    from rich.markup import escape

    print_error(headline)
    console = get_console()
    for error in errors:
        console.print(f"  [red]✗[/red] {escape(error)}")
    if errors:
        console.print(f"{headline}: {errors[0]}", soft_wrap=True, markup=False, highlight=False)


def print_success(message: str) -> None:
    """Print success message in green; the message is never read as Rich markup."""
    from rich.markup import escape

    console = get_console()
    console.print(f"[green]Success:[/green] {escape(message)}")
