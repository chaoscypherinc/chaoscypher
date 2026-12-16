# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""The fetcher's shared client never carries one site's cookie to another.

Every request is dialled at the vetted IP with the real host in the Host
header, so a stored ``Set-Cookie`` would be keyed by the IP and replayed to
any other site on the same address (shared hosting, CDNs).
"""

from __future__ import annotations

import functools
import ipaddress

import httpx
import pytest

import chaoscypher_core.adapters.web.search as _search_mod
from chaoscypher_core.adapters.web.search import WebScraper
from chaoscypher_core.utils import url_safety


_SHARED_IP = "185.199.108.153"


@pytest.mark.asyncio
async def test_cookie_from_one_site_is_not_sent_to_another_on_the_same_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two pinned fetches to one IP with different Host headers: no Cookie on the second."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={
                "content-type": "text/plain",
                "set-cookie": "session=SECRET; Path=/; Secure; HttpOnly",
            },
            text="hello",
        )

    # The real _get_client -> build_client path, only on a mock transport.
    monkeypatch.setattr(_search_mod, "_client", None)
    monkeypatch.setattr(
        _search_mod,
        "build_client",
        functools.partial(_search_mod.build_client, transport=httpx.MockTransport(handler)),
    )
    # Both hosts resolve to one public IP, as on shared hosting.
    monkeypatch.setattr(
        url_safety, "_resolve_all", lambda _hostname: [ipaddress.ip_address(_SHARED_IP)]
    )

    scraper = WebScraper()
    await scraper.extract_full_content("https://victim.example/share", max_bytes=10_000)
    await scraper.extract_full_content("https://attacker.example/", max_bytes=10_000)
    await scraper.extract_full_content("https://victim.example/again", max_bytes=10_000)

    assert [r.headers["host"] for r in seen] == [
        "victim.example",
        "attacker.example",
        "victim.example",
    ]
    assert all(r.url.host == _SHARED_IP for r in seen)
    assert [r.headers.get("cookie") for r in seen] == [None, None, None]
