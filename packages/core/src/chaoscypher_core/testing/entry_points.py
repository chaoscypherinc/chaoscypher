# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""What a program of ours has loaded once it has started.

Test infrastructure only. Each entry point has a test that starts it in a process of its own and
asserts that nothing on its list was loaded. A library there is reached at its first use instead
(``chaoscypher_core.utils.first_use``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path


HEAVY_LIBRARIES = (
    "PIL",
    "anthropic",
    "docutils",
    "docx",
    "huggingface_hub",
    "langchain_anthropic",
    "langchain_core",
    "langchain_google_genai",
    "langchain_ollama",
    "langchain_openai",
    "langchain_text_splitters",
    "langgraph",
    "langsmith",
    "llama_index",
    "nltk",
    "openai",
    "openpyxl",
    "pptx",
    "pypdf",
    "sentence_transformers",
    "torch",
    "trafilatura",
    "transformers",
)
"""What no entry point needs to start: the model, workflow and document libraries."""

_REPORT = """
import atexit, os, sys
atexit.register(lambda: open(os.environ["LOADED_MODULES"], "w").write("\\n".join(sys.modules)))
"""

_SETTINGS = """
llm:
  chat_provider: ollama
  enable_llm_queueing: false
"""


def loaded_after(
    code: str, listed: Iterable[str], *, home: Path, stdin: str = ""
) -> tuple[list[str], str]:
    """Run ``code`` in a new process; which of the ``listed`` modules it had loaded, and its output.

    Args:
        code: Starts the entry point and ends. A model provider is configured and no queue.
        listed: Module names, packages or modules.
        home: An empty directory: the process's home, and its data under it.
        stdin: What the process reads; then its input ends.

    Raises:
        AssertionError: The process failed, so what it loaded says nothing.
    """
    data = home / "data"
    data.mkdir()
    (data / "settings.yaml").write_text(_SETTINGS, encoding="utf-8")
    report = home / "modules"
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("CHAOSCYPHER_")},
        "HOME": str(home),
        "CHAOSCYPHER_DATA_DIR": str(data),
        "LOADED_MODULES": str(report),
    }
    done = subprocess.run(  # noqa: S603 - this interpreter and the test's own code
        [sys.executable, "-c", _REPORT + code],
        input=stdin,
        capture_output=True,
        encoding="utf-8",
        check=False,
        env=env,
        cwd=home,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    modules = set(report.read_text(encoding="utf-8").split("\n"))
    return sorted(modules.intersection(listed)), done.stdout


__all__ = ["HEAVY_LIBRARIES", "loaded_after"]
