# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Importing Cortex builds the app and loads the settings; no test may inherit those.

Until 2026-12-23 the settings loaded while tests were collected held the developer's own data
directory for the whole process, and a test that opened a database by name wrote into it.
"""

from __future__ import annotations

import os
from pathlib import Path

from chaoscypher_core.app_config import get_config_manager, get_settings


# At import, as collecting ``test_main.py`` or a route test does.
_COLLECTED = get_settings()
_COLLECTED_IN = os.environ.get("CHAOSCYPHER_DATA_DIR", "")


def test_collection_does_not_read_the_developers_data_directory() -> None:
    assert Path(_COLLECTED_IN).parent.name.startswith("chaoscypher-collection-")
    # The settings resolve links; a temporary directory may be reached through one.
    assert Path(_COLLECTED.paths.data_dir).resolve() == Path(_COLLECTED_IN).resolve()


def test_a_test_gets_settings_of_its_own_data_directory(data_dir_in_tmp: Path) -> None:
    assert Path(get_settings().paths.data_dir) == data_dir_in_tmp
    assert get_settings().database_dir.is_relative_to(data_dir_in_tmp)
    assert Path(get_config_manager().settings_path).parent == data_dir_in_tmp
