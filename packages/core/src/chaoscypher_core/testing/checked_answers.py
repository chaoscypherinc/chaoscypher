# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A fake Ollama server or hub behind the real, checked clients: no connection is made.

A test cannot give ``httpx.AsyncClient`` a transport of its own here:
:mod:`chaoscypher_core.utils.checked_http` gives it one already.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from functools import partial
from unittest.mock import patch

import httpx

from chaoscypher_core.utils.checked_http import CheckedTransport


Handler = (
    Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]
)

CHECKED_TRANSPORT = "chaoscypher_core.utils.checked_http.CheckedTransport"
"""What to replace by :func:`answering`, for a test that uses ``monkeypatch``."""


def answering(handler: Handler) -> partial[CheckedTransport]:
    """The transport of the checked clients, with ``handler`` in the network's place."""
    return partial(CheckedTransport, inner=httpx.MockTransport(handler))


@contextmanager
def checked_answers(handler: Handler) -> Iterator[None]:
    """``handler`` answers every request of the checked clients made inside the block."""
    with patch(CHECKED_TRANSPORT, answering(handler)):
        yield
