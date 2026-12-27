# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The one-time code that lets another device create the account.

Until the account exists, whoever arrives first could make it theirs. A caller that is not
known to be on the same computer therefore has to give a code that only somebody with
access to the server can read: from its terminal or container log, or with
``cc-cortex setup-code``.

The code lives in a file beside the credentials, readable by its owner alone, and goes away
with the account's creation. It is never logged: :func:`announce` writes past the log files.
"""

from __future__ import annotations

import hmac
import os
import secrets
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from chaoscypher_core.utils.filelock import held_lock
from chaoscypher_core.utils.secure_write import atomic_secret_write


if TYPE_CHECKING:
    from pydantic import SecretStr


logger = structlog.get_logger(__name__)

SETUP_CODE_ENV = "CHAOSCYPHER_SETUP_CODE"
"""A code chosen by whoever starts the server, for installs without a person."""

# No 0/O, 1/I/L or U: people read it from one screen and type it on another.
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # pragma: allowlist secret
_GROUP = 5
_LENGTH = 2 * _GROUP  # 49 bits
MIN_CHOSEN_LENGTH = 10

# The container's log, past the service's log file (see log-prefix.sh).
CONTAINER_LOG = Path("/run/chaoscypher/stdout.fifo")


def _plain(code: str) -> str:
    """``code`` without what people add or change when they type it."""
    return "".join(char for char in code.upper() if char.isalnum())


class SetupCode:
    """The setup code of one installation."""

    def __init__(self, credentials_path: Path, chosen: SecretStr | None = None) -> None:
        """Bind to the installation whose credentials are at ``credentials_path``.

        Args:
            credentials_path: The credentials file; the code's file stands beside it.
            chosen: The code from ``CHAOSCYPHER_SETUP_CODE``, used instead of a made one.
                One that is too short is left out, and a code is made.
        """
        self._path = credentials_path.with_name("setup_code")
        self._chosen: str | None = None
        if chosen is not None and chosen.get_secret_value().strip():
            if len(_plain(chosen.get_secret_value())) >= MIN_CHOSEN_LENGTH:
                self._chosen = chosen.get_secret_value().strip()
            else:
                logger.warning("setup_code_too_short", variable=SETUP_CODE_ENV)

    @property
    def is_chosen(self) -> bool:
        """Whether the person who started the server picked the code."""
        return self._chosen is not None

    def read(self) -> str | None:
        """The current code, or None when there is none yet."""
        if self._chosen is not None:
            return self._chosen
        try:
            return self._path.read_text(encoding="utf-8").strip() or None
        except FileNotFoundError:
            return None

    def ensure(self) -> str:
        """The current code, made now when there is none."""
        code = self.read()
        if code is not None:
            return code
        with held_lock(self._path.with_suffix(".lock")):
            code = self.read()  # another worker may have been first
            if code is None:
                drawn = "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
                code = f"{drawn[:_GROUP]}-{drawn[_GROUP:]}"
                atomic_secret_write(self._path, code, prefix=".setup_code_")
        return code

    def matches(self, given: str) -> bool:
        """Whether ``given`` is the code; capitals, spaces and dashes do not matter."""
        return hmac.compare_digest(_plain(given).encode(), _plain(self.ensure()).encode())

    def discard(self) -> None:
        """Forget the code: the account exists."""
        self._path.unlink(missing_ok=True)


def _write_past_the_log_files(text: str) -> None:
    """Show ``text`` in the container's log or the terminal, and in no file we keep."""
    from chaoscypher_core.app_config.stop_window import is_all_in_one

    if is_all_in_one():
        try:
            # Not blocking: without a reader this must not hold up the server.
            descriptor = os.open(CONTAINER_LOG, os.O_WRONLY | getattr(os, "O_NONBLOCK", 0))
            try:
                os.write(descriptor, text.encode())
            finally:
                os.close(descriptor)
        except OSError as exc:
            # stderr would end up in /data/logs, so say only where to look.
            logger.warning("setup_code_not_shown", error=str(exc), read_with="cc-cortex setup-code")
        return
    sys.stderr.write(text)
    sys.stderr.flush()


def announce(code: SetupCode) -> None:
    """Show the person at the server the code, and what it is for."""
    if code.is_chosen:
        shown = f"The setup code is the one in {SETUP_CODE_ENV}."
    else:
        value = code.ensure()
        shown = (
            f"Setup code: {value}\n"
            f"Or put it in the address: http://<this computer>/setup#code={value}"
        )
    _write_past_the_log_files(
        "\n"
        "------------------------------------------------------------\n"
        "Chaos Cypher has no account yet. To create it, open Chaos\n"
        "Cypher in a browser and enter the setup code when asked.\n\n"
        f"{shown}\n"
        "------------------------------------------------------------\n\n"
    )


__all__ = ["MIN_CHOSEN_LENGTH", "SETUP_CODE_ENV", "SetupCode", "announce"]
