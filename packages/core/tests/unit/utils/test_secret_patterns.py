# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""The secret patterns stay linear: a text built to make them rescan must not stall a worker.

Both readers run on text somebody else wrote (a memory, a log line). Each case is timed at one
size and at eight times that size: a linear pattern takes about eight times as long, a quadratic
one sixty-four. The limit lies between the two, far from both, and only this process's own time
counts, so a busy machine does not decide the result.
"""

from __future__ import annotations

import time

import pytest

from chaoscypher_core.mcp.secrets import looks_like_secret
from chaoscypher_core.utils.secret_patterns import mask_secrets


SMALL = 25_000
GROWTH = 8
LIMIT = 30

UNITS = [
    "a",
    " ",
    "eyJ",
    "eyJaaaaaaaaaa.",
    "sk-",
    "github_pat_",
    "-----BEGIN ",
    "-----BEGIN A ",
    "password",
    "password ",
    "password is ",
    "password is a1",
    "password is a!",
    "password for a ",
    "password for a a a a is ",
    "password=",
    'password="',
    "password='",
    'password="\\',
    "password:\t",
    "secret_access_",
    "token:",
    "authorization: bearer ",
    "bearer ",
    "://",
    "://a",
    "://a:",
    "://:a",
    "://a:@",
    "-----BEGIN PRIVATE KEY-----",  # pragma: allowlist secret
    "-----BEGIN PRIVATE KEY-----\n",  # pragma: allowlist secret
    "-----BEGIN PRIVATE KEY-----aaaaaaaaaaaaaaaaaaaa\\n",  # pragma: allowlist secret
    'password\\": \\"a',
    'password="\\\\',
    '"password": [',
    '"password": ["',
    '"password": {',
    '"password": 1',
    'authorization: digest response="',
    "authorization, '",
    "cookie: a=b; ",
    "password_",
    "curl ",
    "curl -u ",
    "curl -u a:",
    "--password ",
    "sshpass -p",
    "glpat-",
    "xoxb-",
    "hf_",
    "npm_",
    "SG.aaaaaaaaaaaaaaaa",
    "?key=",
    "the token is aaaaaaa1-",
    "password is a1-ed-",
    "pass=a1",
    '"pass": "',
    "pass: a1",
    "passcode: a1",
    "db_pass",
    "username: a ",
    "username: a pass: ",
    "auth=a1",
    "credentials: ",
    "session_id=a",
    "mysql -p",
    "mysql -pa ",
    "mysql a -",
    "://a:b/",
    "://a:b/@",
    "://a:b/a@",
    '"password": {"a": {',
    '"password": {"a": ',
    '"password": {[[],',
    '"password": [[[],',
    '"password": {"a": "\\',
]


def _seconds(read: object, text: str, *, enough: float = 0.0) -> float:
    """The best of three readings; a reading under ``enough`` ends it, the best can only be lower."""
    best = float("inf")
    for _ in range(3):
        start = time.process_time()
        read(text)  # type: ignore[operator]
        best = min(best, time.process_time() - start)
        if best < enough:
            break
    return best


def _small_and_large(read: object, small: str, large: str) -> tuple[float, float, float]:
    """The two times, and the limit the large one must stay under.

    The floor keeps the clock's own step out of the ratio of two tiny readings.
    """
    small_seconds = _seconds(read, small)
    limit = max(LIMIT * small_seconds, 0.1)
    return small_seconds, _seconds(read, large, enough=limit), limit


@pytest.mark.parametrize("read", [looks_like_secret, mask_secrets])
@pytest.mark.parametrize("unit", UNITS)
def test_hostile_text_is_read_in_linear_time(read: object, unit: str) -> None:
    def text(size: int) -> str:
        return (unit * (size // len(unit) + 1))[:size]

    small, large, limit = _small_and_large(read, text(SMALL), text(GROWTH * SMALL))
    assert large < limit, f"{unit!r}: {small:.4f}s -> {large:.4f}s"


@pytest.mark.parametrize("lead", ["password", "password is ", "password:", "eyJ", "://a:", "token"])
@pytest.mark.parametrize("fill", [" ", "a", "1", "\t", "-"])
def test_a_long_run_after_a_keyword_is_read_in_linear_time(lead: str, fill: str) -> None:
    for read in (looks_like_secret, mask_secrets):
        small, large, limit = _small_and_large(
            read, lead + fill * SMALL, lead + fill * (GROWTH * SMALL)
        )
        assert large < limit, f"{lead!r}+{fill!r}: {small:.4f}s -> {large:.4f}s"
