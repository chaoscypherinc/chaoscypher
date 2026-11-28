# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""ChunkingSettings refuses field pairs the chunker cannot honour.

Each of these used to load and fail (or lose text) only at chunking time:
``small_chunk_size`` above ``max_chunk_size`` dropped the tail of every
chunk, ``group_overlap >= group_size`` crashed or emptied every import,
and ``small_chunk_overlap >= small_chunk_size`` made LangChain raise.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from chaoscypher_core.settings import ChunkingSettings, EngineSettings


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"small_chunk_size": 2000}, "must not exceed max_chunk_size"),
        ({"group_size": 1}, "group_overlap (1) must be below group_size (1)"),
        ({"group_size": 2, "group_overlap": 3}, "group_overlap (3) must be below group_size (2)"),
        ({"small_chunk_size": 100}, "small_chunk_overlap (150) must be below"),
    ],
)
def test_inconsistent_pairs_fail_at_load(kwargs: dict[str, int], fragment: str) -> None:
    with pytest.raises(ValidationError, match="chunking: ") as excinfo:
        ChunkingSettings(**kwargs)
    assert fragment in str(excinfo.value)


def test_the_error_reaches_engine_settings_too() -> None:
    with pytest.raises(ValidationError, match="must not exceed max_chunk_size"):
        EngineSettings.model_validate({"chunking": {"small_chunk_size": 2000}})


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"small_chunk_size": 2000, "max_chunk_size": 2400},
        {"group_size": 1, "group_overlap": 0},
        {"small_chunk_size": 1100},  # equal to the cap is fine
    ],
)
def test_consistent_settings_load(kwargs: dict[str, int]) -> None:
    ChunkingSettings(**kwargs)


@pytest.mark.asyncio
async def test_a_larger_chunk_with_a_raised_cap_keeps_every_sentence() -> None:
    """The combination the validator now asks for really chunks without loss."""
    from chaoscypher_core.utils.chunk import ChunkingService

    sentences = [f"Sentence number {i} talks about topic {i % 7}." for i in range(400)]
    text = " ".join(sentences)
    settings = EngineSettings(
        chunking=ChunkingSettings(small_chunk_size=2000, max_chunk_size=2400, min_chunk_size=0)
    )
    result = await ChunkingService(settings).create_chunks(
        full_text=text, source_id="src", store=False
    )
    joined = " ".join(c["content"] for c in result.small_chunks)
    missing = [s for s in sentences if s not in joined]
    assert not missing
