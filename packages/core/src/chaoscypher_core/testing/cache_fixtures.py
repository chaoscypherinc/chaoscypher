# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The user's data directory, and the LLM caches in it, are temporary while tests run.

Test infrastructure only. The caches are on by default and keyed on the
real model build, so a test that embeds or chats through the real factories
with a fake provider would otherwise store fake vectors and answers in the
user's data directory (``<data_dir>/cache/llm``) — and later tests, or the
product, would serve them (found the night the cache landed, 2026-10-06).
The data directory itself is the same hazard the other way round: a test
that resolves a benchmark dataset, reference pack or workspace by its
default root reads whatever the developer's data directory holds (a
dataset overlay placed there for a generic-domain run made the install
tests assert the wrong domain, 2026-10-07). Every package's ``conftest.py``
imports :func:`data_dir_in_tmp` and :func:`llm_cache_in_tmp` the way it
imports ``ollama_offline``.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from chaoscypher_core.settings import DatabaseSettings, use_database_settings


if TYPE_CHECKING:
    from chaoscypher_core.cache.wiring import CacheName
    from chaoscypher_core.settings import EngineSettings


@pytest.fixture(autouse=True)
def data_dir_in_tmp(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Point ``CHAOSCYPHER_DATA_DIR`` at a fresh temporary directory for one test.

    Every default root under the data directory (benchmark datasets and
    their user overlay, reference packs, the workspace, the caches) then
    resolves into it; a test that wants a particular data directory sets the
    variable itself, after this fixture. Settings already memoised by
    ``get_settings`` or the config manager are forgotten: importing Cortex's
    ``main`` builds the app while tests are collected, and what it loaded then
    named another directory for every later test of the process.

    ``CHAOSCYPHER_CONFIG_DIR`` is moved as well: the hub commands take over, and
    delete, a sign-in file of an earlier version that they find there.

    Returns:
        The directory the test's data lives in.
    """
    data_dir = tmp_path_factory.mktemp("data-dir")
    monkeypatch.setenv("CHAOSCYPHER_DATA_DIR", str(data_dir))
    use_database_settings(DatabaseSettings())  # whatever the test before loaded
    monkeypatch.setenv("CHAOSCYPHER_CONFIG_DIR", str(tmp_path_factory.mktemp("config-dir")))
    # Not imported here: a test that never reads the settings does not pay for them.
    if (app_config := sys.modules.get("chaoscypher_core.app_config")) is not None:
        monkeypatch.setattr(app_config, "_settings", None)
        app_config.get_settings.cache_clear()
        app_config.get_config_manager.cache_clear()
    return data_dir


def collect_in_tmp_data_dir() -> None:
    """Point the data and config directories at temporary ones until a test sets its own.

    Test modules are imported before any fixture runs, and an import can load the settings:
    without this it would read the developer's own ``settings.yaml``. Each package's conftest
    calls it. It is no import side effect: a test's child process that imports this package
    must stay in the data directory the test gave it.
    """
    root = Path(tempfile.mkdtemp(prefix="chaoscypher-collection-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    os.environ["CHAOSCYPHER_DATA_DIR"] = str(root / "data")
    os.environ["CHAOSCYPHER_CONFIG_DIR"] = str(root / "config")


@pytest.fixture(autouse=True)
def llm_cache_in_tmp(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Path]:
    """Point every cache store at a fresh temporary directory for the duration of one test.

    ``store_path`` (the one place a store's file is resolved) is patched, the
    ``CHAOSCYPHER_CACHE__DIR`` variable is set for settings loaded from the
    environment, and the process's memoised stores are closed before and
    after, so no store opened by one test is seen by the next.

    Yields:
        The directory the caches use during the test.
    """
    from chaoscypher_core.cache import wiring

    cache_dir = tmp_path_factory.mktemp("llm-cache")

    def tmp_store_path(settings: EngineSettings, name: CacheName) -> Path:
        """``<tmp>/<name>.db`` whatever the settings say."""
        del settings
        return cache_dir / f"{name}.db"

    wiring.close_stores()
    monkeypatch.setattr(wiring, "store_path", tmp_store_path)
    monkeypatch.setenv("CHAOSCYPHER_CACHE__DIR", str(cache_dir))
    try:
        yield cache_dir
    finally:
        wiring.close_stores()


__all__ = ["data_dir_in_tmp", "llm_cache_in_tmp"]
