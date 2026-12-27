# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""A reload must not stop the pool, and an unhealthy instance must come back.

``reload_config`` used to wait for a retired instance's running calls while it
held the lock every selection and every failure report needs. So one settings
save froze all LLM traffic for the whole drain budget, a call that failed
meanwhile could not give its slot back, and its error about the old URL landed
on the new instance of the same id. And ``health_check_all`` had no caller: one
timeout took an instance out of the pool until the next reload.

Real tasks, real semaphores, and a bound on every wait.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any
from unittest.mock import patch

import pytest

from chaoscypher_core.adapters.llm.load_balancer import OllamaLoadBalancer, pool_signature
from chaoscypher_core.settings import LLMSettings, OllamaInstance


_BOUND = 2.0
_PROVIDER = "chaoscypher_core.adapters.llm.providers.ollama_provider.OllamaProvider"


class _FakeProvider:
    """Records its URL; ``up`` says what the health check answers, per URL."""

    up: dict[str, bool] = {}
    checks: list[str] = []

    def __init__(self, config: dict[str, Any]) -> None:
        self.url: str = config["base_url"]

    async def check_health(self) -> bool:
        """Answer from ``up`` (True when not listed) and count the call."""
        type(self).checks.append(self.url)
        return type(self).up.get(self.url, True)


@pytest.fixture(autouse=True)
def _fake_provider() -> Any:
    """Every balancer in this file builds fake providers."""
    _FakeProvider.up = {}
    _FakeProvider.checks = []
    with patch(_PROVIDER, _FakeProvider):
        yield


def _settings(urls: dict[str, str], **values: Any) -> LLMSettings:
    """Real LLM settings with one instance per ``id -> url``."""
    return LLMSettings(
        ollama_instances=[OllamaInstance(id=i, name=i, base_url=u) for i, u in urls.items()],
        **values,
    )


async def _loaded(settings: LLMSettings, *, drain_polls: int = 1000) -> OllamaLoadBalancer:
    """A balancer loaded with ``settings`` that polls a drain every 10 ms."""
    balancer = OllamaLoadBalancer(drain_max_iterations=drain_polls)
    balancer.configure_drain(max_wait=drain_polls, check_interval=0.01)
    await balancer.reload_config(settings)
    return balancer


class _Call:
    """One call that holds its instance until told to end, or to fail."""

    def __init__(self, balancer: OllamaLoadBalancer) -> None:
        self.balancer = balancer
        self.running = asyncio.Event()
        self.end = asyncio.Event()
        self.error: Exception | None = None
        self.instance_id = ""
        self.url = ""
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        async with self.balancer.acquire_instance() as (instance_id, provider):
            self.instance_id, self.url = instance_id, provider.url
            self.running.set()
            await self.end.wait()
            if self.error is not None:
                raise self.error

    async def started(self) -> _Call:
        """Wait until the call holds an instance."""
        await asyncio.wait_for(self.running.wait(), timeout=_BOUND)
        return self

    async def finish(self, error: Exception | None = None) -> None:
        """Let the call end, failing with ``error`` when given."""
        self.error = error
        self.end.set()
        with suppress(ConnectionError):
            await asyncio.wait_for(self.task, timeout=_BOUND)


@pytest.mark.asyncio
async def test_other_instances_serve_while_one_drains() -> None:
    """Removing a busy instance does not stop calls to the others."""
    balancer = await _loaded(_settings({"a": "http://a:1", "b": "http://b:1"}))
    held = await _Call(balancer).started()
    assert held.instance_id == "a"

    reload = asyncio.create_task(balancer.reload_config(_settings({"b": "http://b:1"})))
    await asyncio.sleep(0.05)
    assert not reload.done(), "the reload waits for the running call"

    for _ in range(2):
        other = await _Call(balancer).started()
        assert other.instance_id == "b"
        await other.finish()

    await held.finish()
    await asyncio.wait_for(reload, timeout=_BOUND)
    assert set(balancer.get_stats()["instances"]) == {"b"}


@pytest.mark.asyncio
async def test_a_call_that_fails_during_the_drain_ends_it() -> None:
    """The failing call gives its slot back, and its error is not the new instance's."""
    balancer = await _loaded(_settings({"a": "http://old:1"}))
    held = await _Call(balancer).started()

    reload = asyncio.create_task(balancer.reload_config(_settings({"a": "http://new:1"})))
    await asyncio.sleep(0.05)
    await held.finish(ConnectionError("connection refused by the old url"))
    await asyncio.wait_for(reload, timeout=_BOUND)

    instance = balancer._instances["a"]
    assert instance["base_url"] == "http://new:1"
    assert instance["healthy"] is True
    assert instance["last_error"] is None


@pytest.mark.asyncio
async def test_an_error_after_the_drain_gave_up_is_not_the_new_instances() -> None:
    """The budget ran out, the instance was replaced, then the old call failed."""
    balancer = await _loaded(_settings({"a": "http://old:1"}), drain_polls=2)
    held = await _Call(balancer).started()
    await asyncio.wait_for(balancer.reload_config(_settings({"a": "http://new:1"})), timeout=_BOUND)

    await held.finish(ConnectionError("connection refused by the old url"))

    assert balancer._instances["a"]["healthy"] is True


@pytest.mark.asyncio
async def test_a_new_call_waits_for_the_only_instances_replacement() -> None:
    """With nothing else to serve it, a call waits for the swap and gets the new URL."""
    balancer = await _loaded(_settings({"a": "http://old:1"}))
    held = await _Call(balancer).started()
    reload = asyncio.create_task(balancer.reload_config(_settings({"a": "http://new:1"})))
    await asyncio.sleep(0.03)

    waiting = _Call(balancer)
    await asyncio.sleep(0.03)
    assert not waiting.running.is_set()

    await held.finish()
    await asyncio.wait_for(reload, timeout=_BOUND)
    await waiting.started()
    assert waiting.url == "http://new:1"
    await waiting.finish()


@pytest.mark.asyncio
async def test_one_server_never_gets_two_calls_when_its_instance_is_renamed() -> None:
    """A new id on the URL of a draining instance starts after the drain."""
    balancer = await _loaded(_settings({"a": "http://gpu:1"}))
    held = await _Call(balancer).started()
    reload = asyncio.create_task(balancer.reload_config(_settings({"z": "http://gpu:1"})))
    renamed = _Call(balancer)
    await asyncio.sleep(0.05)
    assert not renamed.running.is_set(), "two calls on one server"

    await held.finish()
    await asyncio.wait_for(reload, timeout=_BOUND)
    assert (await renamed.started()).instance_id == "z"
    await renamed.finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("later", [{}, {"https://gpu.example.com": "made-up-two"}])
async def test_a_changed_key_makes_the_pool_load_again(later: dict[str, str]) -> None:
    """The pool's own health check else goes on with the old key, or without the new one."""
    urls = {"a": "https://gpu.example.com"}
    before = _settings(urls, ollama_api_keys={"https://gpu.example.com": "made-up-one"})
    balancer = await _loaded(before)
    provider = balancer._providers["a"]
    await balancer.ensure_loaded(before)
    assert balancer._providers["a"] is provider

    await asyncio.wait_for(
        balancer.ensure_loaded(_settings(urls, ollama_api_keys=later)), timeout=_BOUND
    )

    assert balancer._providers["a"] is not provider
    assert "made-up" not in pool_signature(before)


@pytest.mark.asyncio
async def test_two_reloads_at_once_leave_the_later_pool() -> None:
    """Reloads run one after the other, in the order they were asked for."""
    balancer = await _loaded(_settings({"a": "http://one:1"}))
    held = await _Call(balancer).started()
    second = asyncio.create_task(balancer.reload_config(_settings({"a": "http://two:1"})))
    await asyncio.sleep(0.03)
    third = asyncio.create_task(balancer.reload_config(_settings({"a": "http://three:1"})))
    await asyncio.sleep(0.03)
    await held.finish()
    await asyncio.wait_for(asyncio.gather(second, third), timeout=_BOUND)

    call = await _Call(balancer).started()
    assert call.url == "http://three:1"
    await call.finish()


@pytest.mark.asyncio
async def test_a_cancelled_reload_still_leaves_a_working_pool() -> None:
    """The save's request went away mid-drain: the new pool is in place all the same."""
    balancer = await _loaded(_settings({"a": "http://old:1"}))
    held = await _Call(balancer).started()
    reload = asyncio.create_task(balancer.reload_config(_settings({"a": "http://new:1"})))
    await asyncio.sleep(0.03)
    reload.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reload

    call = await _Call(balancer).started()
    assert call.url == "http://new:1"
    await call.finish()
    await held.finish()


async def _until_healthy(balancer: OllamaLoadBalancer, instance_id: str) -> None:
    """Wait (bounded) until a re-check put the instance back."""
    async with asyncio.timeout(_BOUND):
        while not balancer._instances[instance_id]["healthy"]:  # noqa: ASYNC110
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_an_unhealthy_instance_comes_back_when_it_answers() -> None:
    """After the interval the next call asks it again; until then it is left alone."""
    urls = {"a": "http://a:1", "b": "http://b:1"}
    balancer = await _loaded(_settings(urls, ollama_unhealthy_recheck_seconds=1.0))
    await balancer.mark_instance_unhealthy("a", "timeout")

    assert await balancer._select_instance() == "b"
    await asyncio.sleep(0.02)
    assert _FakeProvider.checks == [], "asked again before the interval was over"

    balancer._next_recheck["a"] = 0.0  # the interval is over
    assert await balancer._select_instance() == "b", "a call never waits for the check"
    await _until_healthy(balancer, "a")

    assert _FakeProvider.checks == ["http://a:1"], "only the unhealthy one is asked"
    assert {await balancer._select_instance() for _ in range(2)} == {"a", "b"}


@pytest.mark.asyncio
async def test_an_instance_that_is_still_down_stays_out_and_is_asked_once_an_interval() -> None:
    """A failed re-check keeps it out, keeps its error, and waits a whole interval again."""
    _FakeProvider.up = {"http://a:1": False}
    balancer = await _loaded(_settings({"a": "http://a:1", "b": "http://b:1"}))
    await balancer.mark_instance_unhealthy("a", "connection refused")
    balancer._next_recheck["a"] = 0.0

    for _ in range(4):
        assert await balancer._select_instance() == "b"
        await asyncio.sleep(0.01)

    assert _FakeProvider.checks == ["http://a:1"]
    assert balancer._instances["a"]["healthy"] is False
    assert balancer._instances["a"]["last_error"] == "connection refused"


@pytest.mark.asyncio
async def test_a_settings_save_keeps_what_is_known_of_an_instance() -> None:
    """Same URL: still unhealthy, also when its model changed. Another URL: a clean start."""
    urls = {"a": "http://a:1", "b": "http://b:1"}
    balancer = await _loaded(_settings(urls))
    await balancer.mark_instance_unhealthy("a", "connection refused")

    await balancer.reload_config(_settings(urls))
    assert balancer._instances["a"]["healthy"] is False

    await balancer.reload_config(_settings(urls, ollama_chat_model="another:1b"))
    assert balancer._instances["a"]["healthy"] is False
    assert balancer._instances["b"]["healthy"] is True

    await balancer.reload_config(_settings({**urls, "a": "http://moved:1"}))
    assert balancer._instances["a"]["healthy"] is True


@pytest.mark.asyncio
async def test_a_server_that_does_not_answer_holds_back_no_other() -> None:
    """Both are asked at once, and each one's answer counts when it comes."""
    balancer = await _loaded(_settings({"a": "http://a:1", "b": "http://b:1"}))
    never = asyncio.Event()

    async def hang() -> bool:
        await never.wait()
        return False

    balancer._providers["a"].check_health = hang
    for instance_id in ("a", "b"):
        await balancer.mark_instance_unhealthy(instance_id, "timeout")
    check = asyncio.create_task(balancer.health_check_all())

    await _until_healthy(balancer, "b")

    assert balancer._instances["a"]["healthy"] is False
    never.set()
    assert await asyncio.wait_for(check, timeout=_BOUND) == {"a": False, "b": True}


@pytest.mark.asyncio
async def test_a_good_call_marks_its_instance_healthy() -> None:
    """The only instance is used although unhealthy: when it serves, it is healthy."""
    balancer = await _loaded(_settings({"a": "http://a:1"}))
    await balancer.mark_instance_unhealthy("a", "timeout")

    call = await _Call(balancer).started()
    assert balancer._instances["a"]["healthy"] is False
    await call.finish()

    assert balancer._instances["a"]["healthy"] is True
    assert balancer._instances["a"]["last_error"] is None
