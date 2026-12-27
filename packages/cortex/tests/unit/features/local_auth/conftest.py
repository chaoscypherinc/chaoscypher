# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""A setup gate that lets everybody in, for tests of what comes after it."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.types import Scope

from chaoscypher_core.app_config import Settings
from chaoscypher_core.services.local_auth import SetupCode
from chaoscypher_core.utils.network_access import NetworkAccess  # noqa: TC001
from chaoscypher_cortex.features.local_auth.setup_gate import SetupGate


class _OpenGate(SetupGate):
    def code_needed(self, scope: Scope) -> bool:
        return False

    def check_answer(self, scope: Scope, access: NetworkAccess, *, accepted: bool) -> None:
        return


@pytest.fixture
def open_gate(tmp_path: Path) -> SetupGate:
    """No code asked, nothing saved. The real gate is tested in test_setup_gate.py."""
    return _OpenGate(
        SetupCode(tmp_path / "creds.json"),
        lock_path=tmp_path / "setup.lock",
        has_account=lambda: False,
        settings_provider=Settings,
        save_settings=lambda updates: None,
        show=lambda code: None,
    )
