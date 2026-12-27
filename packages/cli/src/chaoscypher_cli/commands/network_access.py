# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Network access - who may reach the server this installation runs.

Example:
    chaoscypher network-access                 # Show the setting
    chaoscypher network-access home-network    # Let other computers in
"""

from __future__ import annotations

import sys

import click

from chaoscypher_core.app_config.network_access import run_network_access_command


@click.command("network-access")
@click.argument("who", required=False, type=click.Choice(["this-computer", "home-network"]))
def network_access(who: str | None) -> None:
    """Show or change who can reach this installation's server.

    Without WHO it shows the setting. A running `chaoscypher serve` follows a change
    when it is started again.
    """
    sys.exit(run_network_access_command(who, click.echo, start_again="`chaoscypher serve`"))
