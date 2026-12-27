# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""``read_capped`` holds a web answer to its limit while it unpacks it."""

from __future__ import annotations

import gzip
import tracemalloc
import zlib
from compression import zstd
from typing import TYPE_CHECKING

import httpx
import pytest

from chaoscypher_core.exceptions import MaxBytesExceeded
from chaoscypher_core.utils.http_body import read_capped


if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable


_TEXT = b"The answer, some of it twice: " * 9_000


def _raw_deflate(data: bytes) -> bytes:
    packer = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return packer.compress(data) + packer.flush()


def _two_frames(data: bytes) -> bytes:
    return zstd.compress(data[:1_000]) + zstd.compress(data[1_000:])


def _answer(body: bytes, coding: str, chunk: int = 16_384) -> httpx.Response:
    async def sent() -> AsyncIterator[bytes]:
        for start in range(0, len(body), chunk):
            yield body[start : start + chunk]

    return httpx.Response(200, headers={"Content-Encoding": coding}, content=sent())


@pytest.mark.parametrize("chunk", [1, 7, 16_384])
@pytest.mark.parametrize(
    ("coding", "pack"),
    [
        ("identity", bytes),
        ("gzip", gzip.compress),
        ("deflate", zlib.compress),
        ("zstd", zstd.compress),
        ("zstd", _two_frames),
        ("deflate, gzip", lambda data: gzip.compress(zlib.compress(data))),
        ("zstd, gzip", lambda data: gzip.compress(zstd.compress(data))),
    ],
)
async def test_a_packed_answer_reads_as_it_was(
    coding: str, pack: Callable[[bytes], bytes], chunk: int
) -> None:
    data = _TEXT if chunk > 1 else _TEXT[:3_000]
    response = _answer(pack(data), coding, chunk)
    await read_capped(response, len(data))
    assert response.content == data
    assert response.text == data.decode()


async def test_deflate_without_its_header_is_read_too() -> None:
    response = _answer(_raw_deflate(_TEXT), "deflate")
    await read_capped(response, len(_TEXT))
    assert response.content == _TEXT


@pytest.mark.parametrize(
    ("coding", "pack"),
    [
        ("gzip", gzip.compress),
        ("deflate", zlib.compress),
        ("zstd", zstd.compress),
        ("gzip, zstd", lambda data: zstd.compress(gzip.compress(data))),
    ],
)
async def test_a_small_answer_that_unpacks_to_hundreds_of_mb_takes_little_memory(
    coding: str, pack: Callable[[bytes], bytes]
) -> None:
    packed = pack(b"\0" * 300_000_000)
    assert len(packed) < 400_000
    response = _answer(packed, coding, chunk=len(packed))
    tracemalloc.start()
    try:
        with pytest.raises(MaxBytesExceeded):
            await read_capped(response, 1_000_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 20_000_000


async def test_what_an_inner_coding_hides_counts() -> None:
    """20 MB of empty zstd frames inside another unpack to nothing at all."""
    packed = zstd.compress(b"\x50\x2a\x4d\x18\x00\x00\x00\x00" * 2_500_000)
    response = _answer(packed, "zstd, zstd")
    with pytest.raises(MaxBytesExceeded):
        await read_capped(response, 1_000_000)


@pytest.mark.parametrize(
    ("coding", "body"),
    [
        ("gzip", b"plain words"),
        ("zstd", b"plain words"),
        ("br", b"plain words"),
        (", ".join(["gzip"] * 6), gzip.compress(b"x")),
    ],
)
async def test_a_body_that_cannot_be_unpacked_is_a_request_error(coding: str, body: bytes) -> None:
    with pytest.raises(httpx.RequestError):
        await read_capped(_answer(body, coding), 1_000)


async def test_an_unknown_coding_leaves_the_body_as_sent() -> None:
    response = _answer(b"plain words", "utf-8")
    await read_capped(response, 1_000)
    assert response.content == b"plain words"


async def test_an_answer_already_in_memory_is_measured() -> None:
    with pytest.raises(MaxBytesExceeded):
        await read_capped(httpx.Response(200, content=b"x" * 11), 10)
