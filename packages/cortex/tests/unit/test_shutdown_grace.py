# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``cc-cortex start`` stops waiting for open requests after the configured grace."""

from __future__ import annotations

from unittest.mock import patch

from click.testing import CliRunner

from chaoscypher_core.app_config import get_settings
from chaoscypher_cortex.main import cli


def test_open_streams_cannot_hold_the_shutdown_past_the_grace() -> None:
    """Uvicorn waits forever by default: one open progress stream meant a SIGKILL."""
    with (
        patch("uvicorn.run") as run,
        patch("chaoscypher_core.database.engine.init_database"),
    ):
        result = CliRunner().invoke(cli, ["start"])

    assert result.exit_code == 0, result.output
    grace = get_settings().shutdown.cortex_shutdown_grace_seconds
    assert run.call_args.kwargs["timeout_graceful_shutdown"] == grace
