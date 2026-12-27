# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Show or change who may reach this installation, from a terminal.

One definition for ``cc-cortex network-access`` (the only command inside the container
image) and ``chaoscypher network-access`` on the host.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
import yaml

from chaoscypher_core.utils.network_access import NetworkAccess, in_container


if TYPE_CHECKING:
    from collections.abc import Callable

    from chaoscypher_core.app_config import SecuritySettings


logger = structlog.get_logger(__name__)

_SECTION_ENV = "CHAOSCYPHER_SECURITY"
NETWORK_ACCESS_ENVS = ("CHAOSCYPHER_SECURITY__NETWORK_ACCESS", _SECTION_ENV)
ALLOWED_HOSTS_ENVS = (
    "CHAOSCYPHER_ALLOWED_HOSTS",
    "CHAOSCYPHER_SECURITY__ALLOWED_HOSTS",
    _SECTION_ENV,
)
"""The environment variables that can win over the saved answer and the saved names."""

ANSWERS: dict[NetworkAccess, str] = {
    NetworkAccess.THIS_COMPUTER: "Only this computer can reach this installation.",
    NetworkAccess.HOME_NETWORK: (
        "Other computers on the home network can reach this installation."
    ),
    NetworkAccess.UNANSWERED: (
        "Not answered yet: this installation is from before the question and works as before."
    ),
}

PUBLISHED_PORT_NOTE = (
    "In a container the published port decides who gets as far as this: start it with "
    "-p 127.0.0.1:80:80 for this computer only, or -p 80:80 for the home network."
)


def variable_that_is_set(names: tuple[str, ...]) -> str:
    """The first of these environment variables that has a value (names in any case)."""
    given = {name.upper() for name, value in os.environ.items() if value.strip()}
    return next((name for name in names if name in given), names[0])


def keep_saved_answer(in_file: dict[str, Any], security: dict[str, Any]) -> None:
    """Put the file's answer back into ``security`` where the environment left none.

    The environment may change the answer, never take it away: without one, other
    computers could reach the installation again.

    Args:
        in_file: The settings file, as it was read.
        security: The section after the environment had its say; changed in place.
    """
    sections = (value for key, value in in_file.items() if str(key).lower() == "security")
    section = next(sections, None)
    if not isinstance(section, dict):
        return
    saved = {str(key).lower(): value for key, value in section.items()}.get("network_access")
    if saved not in (NetworkAccess.THIS_COMPUTER, NetworkAccess.HOME_NETWORK):
        return
    if security.get("network_access") in (None, NetworkAccess.UNANSWERED):
        security["network_access"] = saved
        logger.warning(
            "network_access_kept",
            variable=variable_that_is_set(NETWORK_ACCESS_ENVS),
            note="the variable leaves no answer who may reach this installation; the saved one counts",
        )


def security_in_force(security: SecuritySettings) -> SecuritySettings:
    """What ``security`` comes to once it is saved: the environment may win.

    Found by loading a file that holds it, because a variable can set one value, the whole
    section, or make the section unreadable, and only the loader knows what is left then.
    """
    from chaoscypher_core.app_config import Settings

    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "settings.yaml"
        file.write_text(
            yaml.safe_dump({"security": security.model_dump(mode="json")}), encoding="utf-8"
        )
        return Settings.load_from_yaml(file).security


def _would_leave_files_of_root(folder: Path) -> bool:
    """Whether saving here as root makes a settings file the server cannot read."""
    if sys.platform == "win32" or os.geteuid() != 0:
        return False
    return folder.exists() and folder.stat().st_uid != 0


def run_network_access_command(
    who: str | None, say: Callable[[str], object], *, start_again: str
) -> int:
    """Print the setting, or save ``who`` ("this-computer", "home-network"); the exit code."""
    from chaoscypher_core.app_config import get_config_manager, get_settings

    if who is None:
        say(ANSWERS[get_settings().security.network_access])
        say("Change it with: network-access this-computer | home-network")
    else:
        manager = get_config_manager()
        if _would_leave_files_of_root(Path(manager.settings_path).parent):
            say(
                "Nothing was saved: root would leave a settings file the server cannot read. "
                "Run this as the server's user: docker exec -u appuser ..."
            )
            return 1
        wanted = NetworkAccess(who.replace("-", "_"))
        saved = manager.update_settings({"security": {"network_access": wanted}})
        if saved.security.network_access is not wanted:
            say(
                f"The environment variable {variable_that_is_set(NETWORK_ACCESS_ENVS)} sets this, and "
                "it wins over the saved answer."
            )
            return 1
        say(ANSWERS[wanted])
        say(f"Restart {start_again} for this to take effect.")
    if in_container():
        say(PUBLISHED_PORT_NOTE)
    return 0


__all__ = [
    "ALLOWED_HOSTS_ENVS",
    "ANSWERS",
    "NETWORK_ACCESS_ENVS",
    "PUBLISHED_PORT_NOTE",
    "keep_saved_answer",
    "run_network_access_command",
    "security_in_force",
    "variable_that_is_set",
]
