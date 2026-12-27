# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Core package test fixtures shared across all subdirectories."""

from __future__ import annotations

from chaoscypher_core.testing import (
    collect_in_tmp_data_dir,
    data_dir_in_tmp,  # noqa: F401 — autouse: the data directory is a tmp dir
    llm_cache_in_tmp,  # noqa: F401 — autouse: the LLM caches live in a tmp dir
    logging_left_as_found,  # noqa: F401 — autouse: each test leaves logging as it found it
    ollama_offline,  # noqa: F401 — autouse: no test reaches Ollama
    sqlite_engines_released,  # noqa: F401 — autouse: a test's SQLite engines are released after it
    structlog_for_caplog,  # noqa: F401 — re-exposed as a fixture
)


collect_in_tmp_data_dir()
