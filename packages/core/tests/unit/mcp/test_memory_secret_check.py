# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""``mcp.memory.secret_check``: the credential refusal, on by default, off for a masking caller.

On, ``remember`` refuses a text that looks like a key or a password, as it always has. Off
(a caller such as Tsukumo masks every chat before it is sent), the text is stored and linked
like any other: a chat whose secrets were replaced by ``<secret>`` keeps its other facts.
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from chaoscypher_core.settings import EngineSettings, MemorySettings
from tests.unit.mcp.memory_world import build_world, call, call_raw, memory_sources, settings


if TYPE_CHECKING:
    from tests.fakes.scripted_llm import Script


MASKED = (
    "User: My wifi password is <secret>. Here is my client:\n"
    'token = os.environ["API_TOKEN"]\nUser: I keep bees in Lyon.'
)
RAW = "User: my password: q7Lm2Vx9Tb4Kc8Rz and I keep bees in Lyon."  # gitleaks:allow (made up)
BEES = (
    "E|user|Person||0.9|S1|The speaker\nE|Lyon|Place||0.9|S1|A city\n",
    "R|0|1|located_in|0.9|S1|I keep bees in Lyon\n",
)
SCRIPT: dict[str, Script] = {"I keep bees in Lyon.": BEES}
REFUSED = "Not stored: this looks like a credential. Memories never hold keys or passwords."


def _world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, check: bool
) -> Generator[SimpleNamespace]:
    s: EngineSettings = settings()
    s.mcp.memory.secret_check = check
    w = build_world(tmp_path, monkeypatch, script=SCRIPT, s=s)
    yield w
    w.engine.close()


@pytest.fixture
def checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    yield from _world(tmp_path, monkeypatch, check=True)


@pytest.fixture
def unchecked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[SimpleNamespace]:
    yield from _world(tmp_path, monkeypatch, check=False)


def test_the_check_is_on_by_default() -> None:
    assert MemorySettings().secret_check is True


@pytest.mark.parametrize("text", [RAW, MASKED])
async def test_on_a_text_that_looks_like_a_credential_is_refused(
    checked: SimpleNamespace, text: str
) -> None:
    answer, is_error = await call_raw(checked.server, "remember", {"text": text})
    assert is_error
    assert answer == REFUSED
    assert memory_sources(checked.storage) == []
    assert checked.llm.call_count == 0


async def test_off_a_masked_chat_is_stored_and_its_other_facts_link(
    unchecked: SimpleNamespace,
) -> None:
    answer = await call(unchecked.server, "remember", {"text": MASKED})
    assert "Facts: user located_in Lyon" in answer
    [source] = memory_sources(unchecked.storage)
    chunks, _ = unchecked.storage.get_chunks_by_source(source["id"])
    assert "<secret>" in " ".join(c["content"] for c in chunks)


async def test_off_no_text_is_refused_as_a_credential(unchecked: SimpleNamespace) -> None:
    answer, is_error = await call_raw(unchecked.server, "remember", {"text": RAW})
    assert not is_error
    assert answer.startswith("Remembered")
    assert len(memory_sources(unchecked.storage)) == 1
