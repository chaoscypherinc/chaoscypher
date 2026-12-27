# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The CLI works where the locale is ``C``, as in cron, a bare container or some remote shells.

Python then reads and writes UTF-8 by itself, but a library that asks for the locale's encoding
gets ASCII: Alembic does for ``alembic.ini``. With Python's own rescue switched off
(``PYTHONUTF8=0``) every ``open`` that names no encoding gets ASCII too, as it gets another
encoding than UTF-8 on Windows and under a Latin-1 locale.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest


if TYPE_CHECKING:
    from pathlib import Path


TEXT = "Zoë fährt nach Łódź — 東京 ist weit. " * 20
SETTINGS = """
# Einstellungen für die Prüfung
llm:
  chat_provider: ollama
  ollama_instances:
    - id: closed
      name: geschlossen
      base_url: http://127.0.0.1:9
search:
  enable_vector_search: false
"""


# Without its UTF-8 mode Python cannot read a non-ASCII command line under this locale at all.
@pytest.mark.parametrize(
    ("python", "query"),
    [({}, "Łódź"), ({"PYTHONUTF8": "0", "PYTHONIOENCODING": "utf-8"}, "weit")],
    ids=["utf8-mode", "ascii"],
)
def test_a_document_is_imported_and_found_under_the_c_locale(
    python: dict[str, str], query: str, tmp_path: Path
) -> None:
    document = tmp_path / "reise.txt"
    document.write_text(TEXT, encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    # a port nothing listens on: no model is called
    (data / "settings.yaml").write_text(SETTINGS, encoding="utf-8")
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("CHAOSCYPHER_", "LC_"))}
    env = {
        **kept,
        **python,
        "LC_ALL": "C",
        "LANG": "C",
        "HOME": str(tmp_path),
        "CHAOSCYPHER_DATA_DIR": str(data),
    }

    def chaoscypher(*args: str) -> str:
        """Run ``chaoscypher ARGS`` to its end; its standard output."""
        done = subprocess.run(  # noqa: S603 - the CLI under test
            [sys.executable, "-m", "chaoscypher_cli.__main__", *args],
            env=env,
            capture_output=True,
            encoding="utf-8",
            check=False,
            stdin=subprocess.DEVNULL,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    chaoscypher("db", "create", "reisen")
    chaoscypher("source", "add", str(document), "--index-only", "--summary", query, "-q")
    found = json.loads(chaoscypher("source", "search", query, "--format", "json"))
    assert "Zoë fährt nach Łódź — 東京" in found[0]["label"]
