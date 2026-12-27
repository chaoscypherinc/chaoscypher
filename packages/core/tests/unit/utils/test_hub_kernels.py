# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A local model load never lets transformers download compiled hub kernels.

transformers 5.25 turned hub kernels on by default. These tests ask
transformers' own switch, at the moment each loader builds its model.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from chaoscypher_core.adapters.embedding.local_provider import LocalEmbeddingProvider
from chaoscypher_core.services.workflows.tools.engine.handlers.node_handlers import (
    NodeToolHandlers,
)
from chaoscypher_core.utils.hub_kernels import disable_hub_kernels


@pytest.fixture(autouse=True)
def _no_choice_made(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start with the variable unset and restore it afterwards."""
    monkeypatch.setenv("USE_HUB_KERNELS", "placeholder")  # registers the restore
    monkeypatch.delenv("USE_HUB_KERNELS")


def _kernels_enabled() -> bool:
    from transformers.integrations.hub_kernels import _kernels_enabled as enabled

    return enabled()


def _recording_loader(seen: list[bool]) -> Any:
    """Return a model class stand-in that records the switch when it is built."""

    def build(*_args: Any, **_kwargs: Any) -> MagicMock:
        seen.append(_kernels_enabled())
        model = MagicMock()
        model.encode.return_value = [0.1, 0.2]
        return model

    return build


def test_transformers_enables_kernels_when_nobody_chose() -> None:
    """The premise. If this fails, upstream changed the default and the helper can go."""
    assert _kernels_enabled() is True


@pytest.mark.asyncio
async def test_embedding_loads_run_with_kernels_off(tmp_path: Path) -> None:
    seen: list[bool] = []
    provider = LocalEmbeddingProvider("test-model", 2, tmp_path / "models")
    with patch("sentence_transformers.SentenceTransformer", side_effect=_recording_loader(seen)):
        provider._ensure_model()
        await provider.download_model("test-model")
    assert seen == [False, False]


@pytest.mark.asyncio
async def test_reranker_load_runs_with_kernels_off() -> None:
    seen: list[bool] = []
    handler = NodeToolHandlers.__new__(NodeToolHandlers)
    handler._ranker = None
    handler.search_settings = None
    with patch("sentence_transformers.CrossEncoder", side_effect=_recording_loader(seen)):
        assert await handler._get_ranker() is not None
    assert seen == [False]


def test_an_operator_can_still_turn_kernels_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USE_HUB_KERNELS", "YES")
    disable_hub_kernels()
    assert _kernels_enabled() is True


# ``import x``, ``import x.y as z`` and ``from x import y``, at any indentation.
_LOADER_IMPORT = re.compile(
    r"^\s*(?:import|from)\s+(?:sentence_transformers|transformers)\b", re.MULTILINE
)


@pytest.mark.parametrize(
    ("line", "loads"),
    [
        ("from sentence_transformers import CrossEncoder", True),
        ("    import sentence_transformers", True),
        ("import transformers.pipelines as p", True),
        ("from transformers import AutoModel", True),
        ("import sentence_transformers_extra", False),
        ("# we import transformers later", False),
    ],
)
def test_the_scan_knows_a_loader_import(line: str, loads: bool) -> None:
    assert bool(_LOADER_IMPORT.search(line)) is loads


def test_every_module_that_loads_a_local_model_turns_kernels_off() -> None:
    packages = Path(__file__).resolve().parents[4]
    roots = [packages / name / "src" for name in ("core", "cortex", "neuron", "cli")]
    assert all(root.is_dir() for root in roots)
    loaders = {
        path: text
        for root in roots
        for path in root.rglob("*.py")
        if _LOADER_IMPORT.search(text := path.read_text(encoding="utf-8"))
    }
    assert loaders
    missing = [str(p) for p, text in loaders.items() if "disable_hub_kernels()" not in text]
    assert missing == []


def test_hugging_face_http_client_does_not_log_request_urls() -> None:
    """huggingface-hub 2.x renamed its HTTP client; logging set-up must quiet the new name."""
    code = (
        "import logging\n"
        "from huggingface_hub.utils import httpx\n"
        "from chaoscypher_core.utils.logging import configure_logging\n"
        "configure_logging(log_level='INFO')\n"
        "raise SystemExit(logging.getLogger(httpx.__name__).isEnabledFor(logging.INFO))\n"
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr.decode()
