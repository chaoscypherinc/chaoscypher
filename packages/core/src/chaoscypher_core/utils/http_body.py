# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Reading an answer from the web without trusting it to be of a sane size."""

from __future__ import annotations

import zlib
from compression import zstd
from typing import TYPE_CHECKING, Protocol

import httpx

from chaoscypher_core.exceptions import MaxBytesExceeded


if TYPE_CHECKING:
    from collections.abc import Iterator


# The most one unpacking step may return.
_STEP_BYTES = 64 * 1024
# More codings on one answer than any server has a use for (curl's limit too).
_MAX_CODINGS = 5
# RFC 9659: a zstd answer needs no larger window than 8 MiB. The library's own
# default would let a sender claim 128 MiB of memory.
_ZSTD_OPTIONS: dict[int, int] = {zstd.DecompressionParameter.window_log_max: 23}


class _Unpacker(Protocol):
    """Takes packed bytes and yields unpacked ones, at most ``_STEP_BYTES`` at a time."""

    def feed(self, data: bytes) -> Iterator[bytes]:
        """Unpack ``data``."""
        ...


class _Zlib:
    """``gzip`` and ``deflate``. A ``deflate`` answer may lack the zlib header, as in httpx."""

    def __init__(self, *, gzip: bool) -> None:
        """Start a gzip or a deflate stream."""
        self._unpacker = zlib.decompressobj(zlib.MAX_WBITS | 16 if gzip else zlib.MAX_WBITS)
        self._may_be_raw = not gzip

    def feed(self, data: bytes) -> Iterator[bytes]:
        """Unpack ``data``; what follows the end of the stream is ignored."""
        while not self._unpacker.eof:
            try:
                piece = self._unpacker.decompress(data, _STEP_BYTES)
            except zlib.error:
                if not self._may_be_raw:
                    raise
                self._may_be_raw = False
                self._unpacker = zlib.decompressobj(-zlib.MAX_WBITS)
                continue
            self._may_be_raw = False
            if piece:
                yield piece
            data = self._unpacker.unconsumed_tail
            if not data and len(piece) < _STEP_BYTES:
                return


class _Zstd:
    """``zstd``: one frame or several in a row."""

    def __init__(self) -> None:
        """Start a zstd stream."""
        self._unpacker = zstd.ZstdDecompressor(options=_ZSTD_OPTIONS)

    def feed(self, data: bytes) -> Iterator[bytes]:
        """Unpack ``data``, going on to the next frame after the end of one."""
        while data or not self._unpacker.needs_input:
            if self._unpacker.eof:
                if not data:
                    return
                self._unpacker = zstd.ZstdDecompressor(options=_ZSTD_OPTIONS)
            piece = self._unpacker.decompress(data, _STEP_BYTES)
            data = self._unpacker.unused_data if self._unpacker.eof else b""
            if piece:
                yield piece


def _unpackers_for(response: httpx.Response) -> list[_Unpacker]:
    """One unpacker per coding of the answer, the last applied first; unknown names are skipped."""
    names = [
        name.strip().lower()
        for name in response.headers.get_list("content-encoding", split_commas=True)
    ]
    if len(names) > _MAX_CODINGS:
        msg = f"The answer names {len(names)} content codings"
        raise httpx.DecodingError(msg)
    unpackers: list[_Unpacker] = []
    for name in reversed(names):
        if name in {"gzip", "x-gzip"}:
            unpackers.append(_Zlib(gzip=True))
        elif name == "deflate":
            unpackers.append(_Zlib(gzip=False))
        elif name == "zstd":
            unpackers.append(_Zstd())
        elif name == "br":
            # Its decoder cannot be held to small steps, and nobody asks for it.
            msg = "The answer is packed with brotli, which is not supported"
            raise httpx.DecodingError(msg)
    return unpackers


async def read_capped(response: httpx.Response, max_bytes: int) -> None:
    """Read a streamed response's body, unpacked, so ``response.content`` and the rest work.

    The body is taken as it was sent and unpacked here in small steps: httpx's own
    decoders return all they make of one network read, which for a few kB can be
    hundreds of MB.

    Raises:
        MaxBytesExceeded: The body, as sent or unpacked, is longer than ``max_bytes``;
            the rest is left unread.
        httpx.DecodingError: The body is not what its ``Content-Encoding`` says.
    """
    if response.is_stream_consumed:  # already in memory: only its length is left to check
        if len(response.content) > max_bytes:
            raise _too_large(max_bytes)
        return

    unpackers = _unpackers_for(response)
    body = bytearray()
    # What each stage has returned so far, the network first. Every one is held to the
    # limit, so an answer packed twice cannot hide its size in the middle.
    totals = [0] * (len(unpackers) + 1)

    def take(data: bytes, stage: int) -> None:
        """Count what a stage returned and hand it to the next."""
        totals[stage] += len(data)
        if totals[stage] > max_bytes:
            raise _too_large(max_bytes)
        if stage == len(unpackers):
            body.extend(data)
            return
        for piece in unpackers[stage].feed(data):
            take(piece, stage + 1)

    async for chunk in response.aiter_raw():
        try:
            take(chunk, 0)
        except (zlib.error, zstd.ZstdError) as exc:
            raise httpx.DecodingError(str(exc)) from exc
    response._content = bytes(body)  # noqa: SLF001 - documented httpx idiom for materialising a streamed body


def _too_large(max_bytes: int) -> MaxBytesExceeded:
    """The error for a body over the limit."""
    return MaxBytesExceeded(f"Content exceeded max_bytes={max_bytes}")
