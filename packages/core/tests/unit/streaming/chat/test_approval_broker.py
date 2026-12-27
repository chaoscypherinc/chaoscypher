# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Unit tests for the Valkey-backed tool-approval broker.

The broker carries approval decisions across processes: the chat tool loop
(worker process) registers a pending key and polls it; the REST endpoint
(cortex process) flips the key to the user's decision. Fail-closed: no
decision within the timeout means denial.
"""

from __future__ import annotations

import asyncio

import pytest
from fakeredis import aioredis

from chaoscypher_core.streaming.chat.approval_broker import (
    _TAKE_DECISION_SCRIPT,
    PENDING_SENTINEL,
    ValkeyApprovalBroker,
    _approval_key,
    resolve_tool_approval,
)


class _FakeValkey:
    """Minimal async key-value fake (get/set with ex/keepttl)."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        keepttl: bool = False,
    ) -> None:
        self.store[key] = value
        if ex is not None:
            self.ttls[key] = ex

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def delete(self, key: str) -> None:
        self.store.pop(key, None)

    async def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int | str | None:
        """Emulate the Valkey EVAL command for the broker's two scripts.

        This mirrors ``valkey.asyncio.Valkey.eval`` (server-side Lua), not
        Python's builtin ``eval`` — the ``script`` text is never executed
        here; the fake applies the known semantics to the store.
        """
        if script == _TAKE_DECISION_SCRIPT:
            if self.store.get(keys_and_args[0]) in ("approve", "reject"):
                return self.store.pop(keys_and_args[0])
            return None
        key, expected, new = keys_and_args[0], keys_and_args[1], keys_and_args[2]
        if self.store.get(key) == expected:
            self.store[key] = new
            return 1
        return 0


def _broker(fake: _FakeValkey) -> ValkeyApprovalBroker:
    return ValkeyApprovalBroker(client_getter=lambda: fake)


async def test_request_registers_pending_key_with_ttl() -> None:
    fake = _FakeValkey()
    await _broker(fake).request("c1", "tc-1", "create_node", {"label": "X"}, iteration=1)
    key = _approval_key("c1", "tc-1")
    assert fake.store[key] == PENDING_SENTINEL
    assert fake.ttls[key] > 0


async def test_wait_returns_decision_when_key_flips() -> None:
    fake = _FakeValkey()
    broker = _broker(fake)
    await broker.request("c1", "tc-1", "create_node", {}, iteration=1)
    # Decision arrives before the first poll completes.
    fake.store[_approval_key("c1", "tc-1")] = "approve"
    decision = await broker.wait("c1", "tc-1", timeout_s=5)
    assert decision == "approve"


async def test_wait_times_out_to_timeout_decision() -> None:
    fake = _FakeValkey()
    broker = _broker(fake)
    await broker.request("c1", "tc-2", "delete_node", {}, iteration=1)
    # Nobody answers; sub-second timeout for the test.
    decision = await broker.wait("c1", "tc-2", timeout_s=0.2)
    assert decision == "timeout"


async def test_late_decision_after_timeout_is_refused() -> None:
    """A decision arriving after the waiter gave up must not report success.

    The key's TTL is deliberately ``timeout + 60s`` so a decision at the
    buzzer still lands on a live key — but once ``wait`` has returned
    ``timeout`` nobody will honour it, and the endpoint used to CAS the
    surviving sentinel and answer 204 for a decision that was already dead.
    """
    fake = _FakeValkey()
    broker = _broker(fake)
    await broker.request("c1", "tc-late", "delete_node", {}, iteration=1)

    assert await broker.wait("c1", "tc-late", timeout_s=0.2) == "timeout"

    resolved = await resolve_tool_approval("c1", "tc-late", "approve", client=fake)
    assert resolved is False


async def test_wait_cleans_up_key_after_decision() -> None:
    fake = _FakeValkey()
    broker = _broker(fake)
    await broker.request("c1", "tc-3", "create_edge", {}, iteration=1)
    fake.store[_approval_key("c1", "tc-3")] = "reject"
    decision = await broker.wait("c1", "tc-3", timeout_s=5)
    assert decision == "reject"
    assert _approval_key("c1", "tc-3") not in fake.store


async def test_resolve_flips_pending_key() -> None:
    fake = _FakeValkey()
    await _broker(fake).request("c1", "tc-4", "create_node", {}, iteration=1)
    ok = await resolve_tool_approval("c1", "tc-4", "approve", client=fake)
    assert ok is True
    assert fake.store[_approval_key("c1", "tc-4")] == "approve"


async def test_resolve_misses_when_no_pending_entry() -> None:
    fake = _FakeValkey()
    assert await resolve_tool_approval("c1", "ghost", "approve", client=fake) is False


async def test_resolve_misses_when_already_decided() -> None:
    fake = _FakeValkey()
    fake.store[_approval_key("c1", "tc-5")] = "approve"
    assert await resolve_tool_approval("c1", "tc-5", "reject", client=fake) is False


async def test_resolve_normalizes_decision_values() -> None:
    """Only approve/reject are storable; anything else is rejected as reject."""
    fake = _FakeValkey()
    await _broker(fake).request("c1", "tc-6", "create_node", {}, iteration=1)
    ok = await resolve_tool_approval("c1", "tc-6", "banana", client=fake)  # type: ignore[arg-type]
    assert ok is True
    assert fake.store[_approval_key("c1", "tc-6")] == "reject"


async def test_resolve_concurrent_conflict_first_wins() -> None:
    """Two conflicting resolvers: exactly one wins, no silent override.

    Pins the 2026-06-28 hunter finding's fix (verdict 2026-07-23): the old
    read-then-write let both callers observe PENDING and both write —
    last write silently overrode the first decision. The fake's ``get``
    is made to always claim PENDING (both callers pass the old read
    check); the atomic CAS still lets only the first write through.
    """
    fake = _FakeValkey()
    await _broker(fake).request("c1", "tc-8", "create_node", {}, iteration=1)

    async def _lying_get(key: str) -> str | None:
        return PENDING_SENTINEL

    fake.get = _lying_get  # type: ignore[method-assign]

    first = await resolve_tool_approval("c1", "tc-8", "approve", client=fake)
    second = await resolve_tool_approval("c1", "tc-8", "reject", client=fake)

    assert first is True
    assert second is False
    assert fake.store[_approval_key("c1", "tc-8")] == "approve"


async def test_wait_without_client_fails_closed() -> None:
    """No Valkey available -> deny rather than run the tool."""
    broker = ValkeyApprovalBroker(client_getter=lambda: None)
    decision = await broker.wait("c1", "tc-7", timeout_s=0.2)
    assert decision == "timeout"


# ---------------------------------------------------------------------------
# Real Lua: the fake above never executes ``_RESOLVE_CAS_SCRIPT``; fakeredis
# runs it through lupa, so these pin the script's own semantics.
# ---------------------------------------------------------------------------


async def test_resolve_cas_script_first_decision_wins_and_keeps_ttl() -> None:
    valkey = aioredis.FakeRedis(decode_responses=True)
    key = _approval_key("c1", "tc-lua")
    await valkey.set(key, PENDING_SENTINEL, ex=600)

    assert await resolve_tool_approval("c1", "tc-lua", "approve", client=valkey) is True
    assert await resolve_tool_approval("c1", "tc-lua", "reject", client=valkey) is False
    assert await resolve_tool_approval("c1", "tc-ghost", "approve", client=valkey) is False

    assert await valkey.get(key) == "approve"
    assert await valkey.ttl(key) > 0


async def test_wait_timeout_claim_blocks_late_decision() -> None:
    valkey = aioredis.FakeRedis()
    key = _approval_key("c1", "tc-claim")
    await valkey.set(key, PENDING_SENTINEL, ex=600)

    assert await _broker(valkey).wait("c1", "tc-claim", timeout_s=0) == "timeout"  # type: ignore[arg-type]

    assert await valkey.get(key) == b"timeout"
    assert await resolve_tool_approval("c1", "tc-claim", "approve", client=valkey) is False


async def test_wait_honours_decision_that_won_the_cas_at_the_deadline() -> None:
    """A decision landing after the last poll but before the timeout claim.

    The endpoint's CAS won and answered 204, so the waiter's own claim
    misses; denying the tool then would contradict the accepted decision.
    ``timeout_s=0`` skips the poll loop, modelling exactly that window.
    """
    valkey = aioredis.FakeRedis()
    key = _approval_key("c1", "tc-buzzer")
    await valkey.set(key, PENDING_SENTINEL, ex=600)
    assert await resolve_tool_approval("c1", "tc-buzzer", "approve", client=valkey) is True

    assert await _broker(valkey).wait("c1", "tc-buzzer", timeout_s=0) == "approve"  # type: ignore[arg-type]
    assert await valkey.exists(key) == 0


@pytest.mark.parametrize("timeout_s", [0, 0.3])
async def test_one_approval_goes_to_one_of_two_waiters(timeout_s: float) -> None:
    """At the poll and at the deadline: read and delete are one step.

    Every reply takes a turn of the loop here, as a network round trip does, so
    two waiters that read before either deleted would both get the approval.
    """
    valkey = aioredis.FakeRedis()
    execute = valkey.execute_command

    async def _slow(*args: object, **kwargs: object) -> object:
        reply = await execute(*args, **kwargs)
        await asyncio.sleep(0.01)
        return reply

    valkey.execute_command = _slow  # type: ignore[method-assign]
    key = _approval_key("c1", "one")
    await valkey.set(key, "approve", ex=600)
    broker = _broker(valkey)  # type: ignore[arg-type]
    answers = await asyncio.gather(*(broker.wait("c1", "one", timeout_s) for _ in range(2)))
    assert sorted(answers) == ["approve", "timeout"]
