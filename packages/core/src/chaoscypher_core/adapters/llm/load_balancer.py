# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Ollama Load Balancer - Distributes LLM requests across multiple instances.

Provides hot-reloadable load balancing with per-instance semaphores,
health monitoring, and automatic failover.

Architecture:
    Settings Change → reload_config() → Rebuild instance pool
    Request → async with acquire_instance() as (instance_id, provider) → Execute → released on exit
"""

from __future__ import annotations

import asyncio
import random
import threading
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from functools import cached_property
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import SecretStr


if TYPE_CHECKING:
    from chaoscypher_core.settings import LLMSettings

from chaoscypher_core.adapters.llm.limit import (
    PrioritySemaphore,
    update_llm_semaphore_config,
)
from chaoscypher_core.adapters.llm.providers.ollama_provider import ollama_runtime_config
from chaoscypher_core.exceptions import LLMError


logger = structlog.get_logger(__name__)

# How many times acquire_instance re-selects when the instance it captured is
# retired (drained, or its semaphore replaced by a URL change) while the
# request sat parked on that instance's semaphore. Each attempt costs one
# semaphore round-trip, so the ceiling keeps a reconfiguring pool from
# retrying forever.
_ACQUIRE_MAX_ATTEMPTS = 3


_POOL_SIZING_KEYS: frozenset[str] = frozenset({"llm_max_concurrent", "llm_reserved_interactive"})
"""Provider config keys that size the pool, not the request: the global semaphore owns them,
so a change in the instance count does not rebuild every provider. ``llm_enable_priority`` is
not one of them: every provider stores it and branches on it, so a flip must rebuild them
(2026-10-19 audit — a reload that turned priority off left every provider on True)."""


def balancer_provider_config(llm_settings: LLMSettings, instance_count: int) -> dict[str, Any]:
    """The config every instance's provider is built from (beside its own ``base_url``).

    Args:
        llm_settings: The settings the balancer is (re)loaded with.
        instance_count: How many enabled instances share the global semaphore.

    """
    return {
        # BaseLLMProvider reads config["chat_provider"] in its priority-disabled
        # warning branch; omitting it made reload_config crash with KeyError
        # when llm_enable_priority is False.
        "chat_provider": "ollama",
        "ollama_chat_model": llm_settings.ollama_chat_model,
        **ollama_runtime_config(llm_settings),
        "ai_temperature": llm_settings.ai_temperature,
        "ai_max_tokens": llm_settings.ai_max_tokens,
        "stream_chunk_timeout": llm_settings.stream_chunk_timeout,
        "ollama_health_check_timeout": llm_settings.ollama_health_check_timeout,
        "ollama_recovery_delay": llm_settings.ollama_recovery_delay,
        # Per-instance providers read these two like the single-instance
        # factory path does; omitting them silently dropped the determinism pin
        # and the request timeout on multi-instance setups.
        "seed": llm_settings.seed,
        "llm_request_timeout": llm_settings.llm_request_timeout,
        "llm_max_concurrent": instance_count,  # Match instance count
        "llm_reserved_interactive": llm_settings.llm_reserved_interactive,
        "llm_enable_priority": llm_settings.llm_enable_priority,
    }


def provider_config_fingerprint(config: dict[str, Any]) -> str:
    """What a built provider answers with: its config without :data:`_POOL_SIZING_KEYS`.

    Model, decoding (temperature, seed, output cap), runtime options, timeouts
    and the URL. Until audit wave 5 ``reload_config`` rebuilt a provider only
    when its URL changed, so a second factory asking for another model, seed
    or temperature on the same URL got the first factory's providers. A server's
    API key counts by its value (as text a secret is the same row of stars).
    """
    import hashlib
    import json

    def plain(value: object) -> str:
        """What stands for a value JSON has no form for."""
        return value.get_secret_value() if isinstance(value, SecretStr) else str(value)

    kept = {k: v for k, v in config.items() if k not in _POOL_SIZING_KEYS}
    return hashlib.sha256(json.dumps(kept, sort_keys=True, default=plain).encode()).hexdigest()


def pool_signature(llm_settings: LLMSettings) -> str:
    """What names the instance pool settings ask for: the enabled instances' ids and URLs, the strategy, the servers' API keys.

    The keys as a digest: the signature is plain text. They count because the pool's
    own providers send them (the health check of a failed instance).

    Not the model or the decoding: those are served per caller
    (:meth:`OllamaLoadBalancer.acquire_instance` with ``llm_settings``), so a
    second config in the process does not drain and rebuild the pool.
    """
    import json

    from chaoscypher_core.utils.ollama_auth import ollama_keys

    enabled = sorted(
        (str(d.get("id")), str(d.get("base_url")))
        for d in (inst.model_dump() for inst in (llm_settings.ollama_instances or []))
        if d.get("enabled", True)
    )
    return json.dumps(
        {
            "instances": enabled,
            "strategy": llm_settings.ollama_load_balancing,
            "keys": provider_config_fingerprint({"ollama_api_keys": ollama_keys(llm_settings)}),
        },
        sort_keys=True,
    )


MAX_CONFIG_PROVIDERS = 16
"""How many providers built for callers' own configs the pool keeps (a sweep makes one per config)."""


class OllamaLoadBalancer:
    """Manages multiple Ollama instances with per-instance semaphores.

    Features:
    - Hot reload: Update instances without restart via reload_config()
    - Per-instance semaphores: Prevents overloading any single instance
    - Load balancing strategies: round_robin, least_loaded, random
    - Health monitoring: Leaves an unhealthy instance out and asks it again every
      ``ollama_unhealthy_recheck_seconds``, so one that answers comes back by itself
    - Graceful draining: Waits for in-flight requests before removing instances, while
      the other instances go on serving

    Example:
        >>> balancer = OllamaLoadBalancer()
        >>> await balancer.reload_config(settings.llm)
        >>> async with balancer.acquire_instance(high_priority=True) as (instance_id, provider):
        ...     result = await provider.chat(messages)
    """

    _recheck_interval: float = 0.0
    """Seconds between two health checks of an unhealthy instance; 0 until settings are loaded."""

    @cached_property
    def _reload_lock(self) -> asyncio.Lock:
        """Held for a whole reload, drains included; ``_lock`` only for a step without a wait."""
        return asyncio.Lock()

    @cached_property
    def _retiring(self) -> set[str]:
        """Instances that finish the calls they have and get no new ones."""
        return set()

    @cached_property
    def _pool_changed(self) -> asyncio.Event:
        """Wakes the calls that wait for a replacement (:meth:`_announce_pool_change`)."""
        return asyncio.Event()

    @cached_property
    def _next_recheck(self) -> dict[str, float]:
        """When (monotonic clock) an unhealthy instance is asked again; not listed: now."""
        return {}

    @cached_property
    def _recheck_tasks(self) -> set[asyncio.Task[Any]]:
        """The running re-checks (a task nobody holds can be collected)."""
        return set()

    def __init__(self, drain_max_iterations: int = 10) -> None:
        """Initialize empty load balancer (call reload_config to populate).

        Args:
            drain_max_iterations: Max poll iterations when draining an instance.
                The worker, which runs the model calls, sets it from
                ``timeouts.instance_drain_max_wait`` (:meth:`configure_drain`).

        """
        self._instances: dict[str, dict[str, Any]] = {}  # id -> instance config
        self._providers: dict[str, Any] = {}  # id -> OllamaProvider instance
        self._semaphores: dict[str, PrioritySemaphore] = {}  # id -> semaphore
        self._strategy: str = "round_robin"
        self._round_robin_index: int = 0
        self._lock = asyncio.Lock()
        self._config_version: int = 0
        self._global_config: dict[str, Any] = {}  # Shared model config
        self._pool_signature: str | None = None  # pool_signature() of the last load
        self._drain_max_wait: int = drain_max_iterations
        self._drain_check_interval: float = 1.0

    def configure_drain(
        self,
        max_wait: int,
        check_interval: float,
    ) -> None:
        """Set drain timeout parameters (call before reload_config if overriding defaults).

        Args:
            max_wait: Maximum seconds to wait when draining an instance.
            check_interval: Seconds between drain checks.

        """
        self._drain_max_wait = max_wait
        self._drain_check_interval = check_interval

    async def reload_config(self, llm_settings: LLMSettings) -> None:
        """Hot reload instances from updated settings.

        Gracefully handles:
        - Adding new instances
        - Removing old instances (waits for in-flight requests)
        - Updating strategy

        Calls go on meanwhile: an instance that stays serves them, and one that is
        replaced takes no new call until its running ones are done. Two reloads run
        one after the other.

        Args:
            llm_settings: LLMSettings object with ollama_instances list
        """
        async with self._reload_lock:
            await self._reload(llm_settings)

    async def ensure_loaded(self, llm_settings: LLMSettings) -> None:
        """Load the pool these settings ask for, unless it is the pool already loaded.

        One check and reload under the reload lock (audit wave 6: the
        factory read the fingerprint, reloaded and acquired as three steps, so
        two configs in one process could get each other's provider). Only the
        pool is compared (:func:`pool_signature`): the model and decoding are
        served per caller by :meth:`acquire_instance`. A pool that is being
        changed to these settings counts as loaded: selection waits for it.
        """
        wanted = pool_signature(llm_settings)
        if self._is_loaded(wanted):
            return
        async with self._reload_lock:
            if not self._is_loaded(wanted):
                await self._reload(llm_settings)

    def _is_loaded(self, signature: str) -> bool:
        """Whether the pool is the one ``signature`` names."""
        return bool(self._config_version) and getattr(self, "_pool_signature", None) == signature

    async def _reload(self, llm_settings: LLMSettings) -> None:
        """The body of :meth:`reload_config`; the caller holds ``self._reload_lock``.

        ``self._lock`` is not held while instances drain: every selection and every
        failure report needs it. Whatever stops the reload, the pool ends as the new
        settings ask, with the drains cut short.
        """
        async with self._lock:
            previous = dict(self._instances)
            wanted = self._start_reload(llm_settings)
            retiring = sorted(self._retiring)

        done = False
        try:
            self._add_ready_instances(wanted, previous)
            # Concurrent requests match the instances
            if wanted:
                reserved = llm_settings.llm_reserved_interactive
                await update_llm_semaphore_config(
                    max_concurrent=len(wanted), reserved_high_priority=reserved
                )
                logger.info(
                    "global_semaphore_updated_from_instances",
                    max_concurrent=len(wanted),
                    reserved_high_priority=reserved,
                )

            async def replace(instance_id: str) -> None:
                """Drain one instance, then add what may take its place."""
                await self._drain_and_remove_instance(instance_id)
                self._add_ready_instances(wanted, previous)

            # Together, so an idle instance is not out while a busy one drains; all
            # awaited, so none is left running when one fails.
            for outcome in await asyncio.gather(
                *(replace(instance_id) for instance_id in retiring), return_exceptions=True
            ):
                if isinstance(outcome, BaseException):
                    raise outcome
            done = True
        finally:
            if not done:
                self._pool_signature = None  # the next ensure_loaded loads again
            self._finish_reload(wanted, previous)

        logger.info(
            "load_balancer_config_reloaded",
            instances=len(wanted),
            strategy=self._strategy,
            version=self._config_version,
            instance_ids=list(wanted),
        )

    def _start_reload(self, llm_settings: LLMSettings) -> dict[str, dict[str, Any]]:
        """Take over the settings and mark the instances to replace; the wanted instances by id."""
        # ollama_instances is non-empty by default (LLMSettings seeds a
        # single "default" instance), so this should always have entries.
        instances_config = llm_settings.ollama_instances or []

        # Build new instance map (only enabled instances).
        # ``ollama_instances`` is typed ``list[OllamaInstance]``; settings
        # validation rejects bare dicts before they reach the load balancer.
        new_instances: dict[str, dict[str, Any]] = {}
        for inst in instances_config:
            inst_dict = inst.model_dump()
            if inst_dict.get("enabled", True):
                new_instances[inst_dict["id"]] = inst_dict

        if not new_instances:
            logger.warning(
                "load_balancer_no_enabled_instances",
                configured=len(instances_config),
            )

        # Store shared config for provider creation
        # llm_max_concurrent is set to instance count to match available capacity
        instance_count = len(new_instances)
        self._global_config = balancer_provider_config(llm_settings, instance_count)
        self._strategy = llm_settings.ollama_load_balancing
        self._recheck_interval = llm_settings.ollama_unhealthy_recheck_seconds
        self._config_version += 1
        self._pool_signature = pool_signature(llm_settings)

        # Replace a provider whose config moved (URL, model, decoding, options):
        # a provider answers with the config it was built from.
        for instance_id in self._providers:
            inst_config = new_instances.get(instance_id)
            if inst_config is None or self._built_fingerprints.get(
                instance_id
            ) != provider_config_fingerprint(self._provider_config(inst_config)):
                self._retiring.add(instance_id)
            else:
                # Just update config (name, etc.)
                self._instances[instance_id] = self._keep_health(
                    inst_config, self._instances.get(instance_id)
                )
        return new_instances

    @staticmethod
    def _keep_health(inst_config: dict[str, Any], before: dict[str, Any] | None) -> dict[str, Any]:
        """``inst_config`` with what is known of the server it had before, if it is the same one."""
        if before is None or before.get("base_url") != inst_config["base_url"]:
            return inst_config
        known = ("healthy", "last_health_check", "last_error")
        return {**inst_config, **{key: before[key] for key in known if key in before}}

    def _add_ready_instances(
        self, wanted: dict[str, dict[str, Any]], previous: dict[str, dict[str, Any]]
    ) -> None:
        """Add the wanted instances that are missing and whose place is free, and wake the waiting.

        Not one on the URL of an instance that still drains: that server is busy.
        """
        draining = {self._instances.get(i, {}).get("base_url") for i in self._retiring}
        try:
            for instance_id, inst_config in wanted.items():
                if instance_id not in self._providers and inst_config["base_url"] not in draining:
                    self._add_instance(
                        instance_id, self._keep_health(inst_config, previous.get(instance_id))
                    )
        finally:
            self._announce_pool_change()

    def _finish_reload(
        self, wanted: dict[str, dict[str, Any]], previous: dict[str, dict[str, Any]]
    ) -> None:
        """Leave the pool as ``wanted``, in its order, also after a reload that was cut short."""
        for instance_id in sorted(self._retiring):
            self._remove_instance(instance_id)
        self._add_ready_instances(wanted, previous)
        self._instances = {i: self._instances[i] for i in wanted if i in self._instances}

    def _announce_pool_change(self) -> None:
        """Let every call that waits for an instance look again."""
        self._pool_changed.set()
        self._pool_changed.clear()

    @property
    def _built_fingerprints(self) -> dict[str, str]:
        """Each live provider's :func:`provider_config_fingerprint` at build time."""
        built: dict[str, str] = self.__dict__.setdefault("_provider_fingerprints", {})
        return built

    @property
    def _keyed_providers(self) -> dict[tuple[str, str], Any]:
        """Providers built for a caller's config: ``(instance_id, fingerprint) -> provider``.

        Least recently used first, at most :data:`MAX_CONFIG_PROVIDERS`.
        """
        keyed: dict[tuple[str, str], Any] = self.__dict__.setdefault("_providers_by_config", {})
        return keyed

    def _provider_for(self, instance_id: str, llm_settings: LLMSettings) -> Any:
        """The provider of ``instance_id`` built from ``llm_settings``: keyed by its fingerprint.

        The pool's own provider when the loaded config is the caller's; else
        one built (once) for that config on the instance's URL. The instance's
        semaphore still governs it: one GPU, one slot, whatever the config.
        """
        config = {
            **balancer_provider_config(llm_settings, len(self._instances)),
            "base_url": self._instances[instance_id]["base_url"],
        }
        fingerprint = provider_config_fingerprint(config)
        if self._built_fingerprints.get(instance_id) == fingerprint:
            return self._providers[instance_id]
        key = (instance_id, fingerprint)
        provider = self._keyed_providers.pop(key, None)
        if provider is None:
            from chaoscypher_core.adapters.llm.providers.ollama_provider import OllamaProvider

            provider = OllamaProvider(config)
            logger.info(
                "load_balancer_provider_built_for_config",
                instance_id=instance_id,
                model=config.get("ollama_chat_model"),
            )
        self._keyed_providers[key] = provider  # last: the most recently used
        while len(self._keyed_providers) > MAX_CONFIG_PROVIDERS:
            # dropped, not closed: a call may still be running on it
            self._keyed_providers.pop(next(iter(self._keyed_providers)))
        return provider

    @property
    def config_fingerprint(self) -> str:
        """The fingerprint of the shared provider config the pool was last loaded with."""
        return provider_config_fingerprint(self._global_config)

    def _provider_config(self, inst_config: dict[str, Any]) -> dict[str, Any]:
        """An instance's provider config: the shared config with its own ``base_url``."""
        return {**self._global_config, "base_url": inst_config["base_url"]}

    def _add_instance(self, instance_id: str, inst_config: dict[str, Any]) -> None:
        """Add a new instance with provider and semaphore."""
        # Build provider config — `base_url` is the per-instance URL the
        # OllamaProvider reads at __init__ time.
        provider_config = self._provider_config(inst_config)

        # Create provider and semaphore (lazy import to avoid loading SDK at startup)
        from chaoscypher_core.adapters.llm.providers.ollama_provider import OllamaProvider

        self._providers[instance_id] = OllamaProvider(provider_config)
        self._built_fingerprints[instance_id] = provider_config_fingerprint(provider_config)
        self._semaphores[instance_id] = PrioritySemaphore(
            max_concurrent=1,  # One slot per instance
            reserved_high_priority=0,
        )
        self._instances[instance_id] = inst_config

        logger.info(
            "load_balancer_instance_added",
            instance_id=instance_id,
            name=inst_config.get("name"),
            base_url=inst_config.get("base_url"),
        )

    @staticmethod
    def _pending_requests(sem: PrioritySemaphore) -> int:
        """Count what an instance still owes: granted slots plus parked waiters.

        ``active_count`` alone only sees slots already granted. A request queued
        behind the current holder is invisible to it — and with
        ``max_concurrent=1`` per instance, queueing is the normal state, not an
        edge case. Draining on ``active_count`` alone therefore removes
        instances that still have live requests attached to them.
        """
        return (
            sem.active_count + sem.high_priority_waiters.qsize() + sem.low_priority_waiters.qsize()
        )

    async def _drain_and_remove_instance(self, instance_id: str) -> None:
        """Wait for in-flight *and* queued requests, then remove the instance.

        The poll counts parked waiters alongside granted slots so a request
        queued behind the current holder keeps the instance alive until it has
        had its turn. If the budget runs out with work still attached, the
        instance is removed anyway — ``reload_config`` must not be blockable by
        a stuck request — and ``acquire_instance`` detects the retirement when
        the waiter is woken and re-selects instead of failing.
        """
        if instance_id not in self._semaphores:
            return

        sem = self._semaphores[instance_id]

        # Wait for in-flight + queued requests to complete (configurable timeout)
        for _ in range(self._drain_max_wait):
            if self._pending_requests(sem) == 0:
                break
            logger.info(
                "load_balancer_draining_instance",
                instance_id=instance_id,
                active_count=sem.active_count,
                waiting_high=sem.high_priority_waiters.qsize(),
                waiting_low=sem.low_priority_waiters.qsize(),
            )
            await asyncio.sleep(self._drain_check_interval)

        stranded = self._pending_requests(sem)
        if stranded:
            logger.warning(
                "load_balancer_drain_budget_exhausted",
                instance_id=instance_id,
                pending=stranded,
                action="removing_anyway_waiters_reselect_on_wake",
            )

        self._remove_instance(instance_id)

    def _remove_instance(self, instance_id: str) -> None:
        """Take an instance out of the pool, with everything built for it."""
        self._retiring.discard(instance_id)
        self._providers.pop(instance_id, None)
        self._semaphores.pop(instance_id, None)
        self._instances.pop(instance_id, None)
        self._built_fingerprints.pop(instance_id, None)
        for key in [k for k in self._keyed_providers if k[0] == instance_id]:
            self._keyed_providers.pop(key, None)

        logger.info("load_balancer_instance_removed", instance_id=instance_id)

    @staticmethod
    def _unavailable_error(reason: str) -> LLMError:
        """Build the classifiable error raised when acquisition cannot be resolved.

        Requests that lose their instance mid-wait must surface an ``LLMError``
        the provider error classifier understands, never the bare ``KeyError``
        that indexing a popped ``_providers`` entry used to raise into a live
        chat turn or extraction chunk.
        """
        return LLMError(
            message=f"No Ollama instance available: {reason}",
            code="LLM_INSTANCE_UNAVAILABLE",
            provider="ollama",
            is_retryable=True,
            suggested_action="Retry shortly — the instance pool was reconfigured mid-request.",
        )

    @asynccontextmanager
    async def acquire_instance(
        self, high_priority: bool = False, *, llm_settings: LLMSettings | None = None
    ) -> Any:
        """Get an available instance based on load balancing strategy.

        Blocks until an instance slot is available. Use as async context manager.

        A request can sit parked on an instance's semaphore for as long as the
        current holder runs, and ``reload_config`` may drain (or, on a URL
        change, drain and re-add) that instance meanwhile. On wake we therefore
        re-check that the captured instance is still registered *and* still
        governed by the semaphore whose slot we hold; otherwise the slot is
        handed back and selection is retried, bounded by
        ``_ACQUIRE_MAX_ATTEMPTS``.

        Args:
            high_priority: If True, jumps ahead in queue
            llm_settings: The caller's settings: the provider yielded is one
                built from them (:meth:`_provider_for`, keyed by config
                fingerprint), whatever config the pool was last loaded with
                (audit wave 6). None: the pool's own provider.

        Yields:
            Tuple of (instance_id, provider)

        Raises:
            RuntimeError: If no instances are configured
            LLMError: If the pool emptied, or every attempt landed on an
                instance retired while the request waited.

        Example:
            >>> async with balancer.acquire_instance(high_priority=True) as (inst_id, provider):
            ...     result = await provider.chat(messages)
        """
        if not self._providers and not self._retiring:
            raise self._unavailable_error("No Ollama instances configured")

        for attempt in range(1, _ACQUIRE_MAX_ATTEMPTS + 1):
            # Select instance based on strategy
            try:
                instance_id = await self._select_instance()
            except RuntimeError as exc:
                # The pool drained to empty while we waited — classify it.
                raise self._unavailable_error(str(exc)) from exc

            sem = self._semaphores.get(instance_id)
            if sem is None:
                # Removed between selection and lookup; never index blind.
                logger.warning(
                    "load_balancer_instance_retired_before_acquire",
                    instance_id=instance_id,
                    attempt=attempt,
                )
                continue

            # Use the semaphore's context manager
            async with sem.acquire(high_priority=high_priority):
                # Re-validate after the wait: the slot we now hold is only
                # meaningful if this semaphore still governs this instance.
                provider = self._providers.get(instance_id)
                if provider is None or self._semaphores.get(instance_id) is not sem:
                    logger.warning(
                        "load_balancer_instance_retired_while_waiting",
                        instance_id=instance_id,
                        attempt=attempt,
                        reason="removed" if provider is None else "semaphore_replaced",
                    )
                    # Exiting the block releases the slot on the retired
                    # semaphore before we re-select.
                    continue

                if llm_settings is not None:
                    provider = self._provider_for(instance_id, llm_settings)

                logger.debug(
                    "load_balancer_instance_acquired",
                    instance_id=instance_id,
                    strategy=self._strategy,
                    high_priority=high_priority,
                )
                try:
                    yield instance_id, provider
                except Exception as e:
                    # Mark instance as unhealthy if connection error
                    error_str = str(e).lower()
                    if (
                        "connect" in error_str
                        or "connection" in error_str
                        or "timeout" in error_str
                    ):
                        await self.mark_instance_unhealthy(instance_id, str(e), held=sem)
                    raise
                else:
                    await self._mark_instance_served(instance_id, held=sem)
                finally:
                    logger.debug("load_balancer_instance_released", instance_id=instance_id)
                return

        exhausted = (
            f"every instance selected across {_ACQUIRE_MAX_ATTEMPTS} attempts was retired "
            "while the request waited"
        )
        raise self._unavailable_error(exhausted)

    async def _select_instance(self) -> str:
        """Select instance based on configured strategy.

        Holds ``self._lock`` for the full duration of the read/write
        sequence: reads from ``self._instances`` / ``self._providers`` /
        ``self._semaphores`` and the increment of ``self._round_robin_index``
        would otherwise race with ``reload_config`` (which can pop entries
        mid-select). When every instance is being replaced, waits without the
        lock for the first replacement: at most the drain budget.
        """
        while True:
            async with self._lock:
                self._start_due_rechecks()
                serving = [i for i in self._providers if i not in self._retiring]
                if serving:
                    return self._choose(serving)
                if not self._retiring:
                    raise RuntimeError("No Ollama instances available")
            await self._pool_changed.wait()

    def _choose(self, serving: list[str]) -> str:
        """One of ``serving`` by the strategy: a healthy one, or any when none is."""
        ids = [
            inst_id
            for inst_id, inst in self._instances.items()
            if inst.get("healthy", True) and inst_id in serving
        ] or serving

        if self._strategy == "least_loaded":
            # Pick instance with fewest active + waiting requests
            return min(ids, key=lambda i: self._pending_requests(self._semaphores[i]))

        if self._strategy == "random":
            return random.choice(ids)  # noqa: S311 - not cryptographic

        # round_robin, and the default for unknown strategies
        idx = self._round_robin_index % len(ids)
        self._round_robin_index += 1
        return ids[idx]

    def _start_due_rechecks(self) -> None:
        """Ask the unhealthy instances whose interval is over again, beside the calls.

        Started by a call and not by a timer: a pool nobody uses asks nothing, and the
        call that starts it does not wait for the answer.
        """
        if not self._recheck_interval:
            return
        now = time.monotonic()
        due = {
            inst_id
            for inst_id, inst in self._instances.items()
            if not inst.get("healthy", True)
            and inst_id in self._providers
            and inst_id not in self._retiring
            and self._next_recheck.get(inst_id, now) <= now
        }
        if not due:
            return
        self._next_recheck.update(dict.fromkeys(due, now + self._recheck_interval))
        task = asyncio.create_task(self.health_check_all(due))
        self._recheck_tasks.add(task)
        task.add_done_callback(self._recheck_tasks.discard)

    def get_total_capacity(self) -> int:
        """Get total concurrent slots across all instances."""
        return len(self._providers)

    def get_stats(self) -> dict[str, Any]:
        """Get load balancer statistics."""
        instance_stats = {}
        for inst_id, sem in self._semaphores.items():
            instance_stats[inst_id] = {
                "name": self._instances.get(inst_id, {}).get("name", inst_id),
                "base_url": self._instances.get(inst_id, {}).get("base_url"),
                "healthy": self._instances.get(inst_id, {}).get("healthy", True),
                "active": sem.active_count,
                "waiting_high": sem.high_priority_waiters.qsize(),
                "waiting_low": sem.low_priority_waiters.qsize(),
            }

        return {
            "strategy": self._strategy,
            "config_version": self._config_version,
            "total_instances": len(self._providers),
            "total_capacity": self.get_total_capacity(),
            "instances": instance_stats,
        }

    async def health_check_all(self, instance_ids: set[str] | None = None) -> dict[str, bool]:
        """Check health of all instances (or of ``instance_ids``) and update their status.

        All at once, and each answer counts when it comes: a server that does not
        answer holds back no other.

        Returns:
            Dict mapping instance_id to health status.
        """
        asked = {
            inst_id: provider
            for inst_id, provider in self._providers.items()
            if instance_ids is None or inst_id in instance_ids
        }
        answers = await asyncio.gather(*(self._check_health(*one) for one in asked.items()))
        return dict(zip(asked, answers, strict=True))

    async def _check_health(self, instance_id: str, provider: Any) -> bool:
        """Ask one instance and write down its answer.

        The call runs without the lock, so it does not block acquire_instance();
        the write is under it, so it cannot race with reload_config().
        """
        error: str | None = None
        try:
            is_healthy = bool(await provider.check_health())
            logger.info("load_balancer_health_check", instance_id=instance_id, healthy=is_healthy)
        except Exception as e:
            is_healthy, error = False, str(e)
            logger.warning(
                "load_balancer_health_check_failed", instance_id=instance_id, error=error
            )
        async with self._lock:
            # Not when the instance was removed or replaced during the check
            if instance_id in self._instances and self._providers.get(instance_id) is provider:
                self._write_health(instance_id, healthy=is_healthy, error=error)
        return is_healthy

    def _write_health(self, instance_id: str, *, healthy: bool, error: str | None = None) -> None:
        """Set an instance's health; the caller holds the lock."""
        instance = self._instances[instance_id]
        instance["healthy"] = healthy
        instance["last_health_check"] = datetime.now(UTC).isoformat()
        if healthy:
            instance["last_error"] = None
        elif error:  # a plain "no" says less than the error it was marked with
            instance["last_error"] = error

    async def _mark_instance_served(self, instance_id: str, *, held: PrioritySemaphore) -> None:
        """A call went well: an instance that was marked unhealthy is healthy again."""
        if self._instances.get(instance_id, {}).get("healthy", True):
            return
        async with self._lock:
            if instance_id in self._instances and self._semaphores.get(instance_id) is held:
                self._write_health(instance_id, healthy=True)
                logger.info("load_balancer_instance_healthy_again", instance_id=instance_id)

    async def mark_instance_unhealthy(
        self, instance_id: str, error: str, *, held: PrioritySemaphore | None = None
    ) -> None:
        """Mark an instance as unhealthy after a failure, until it answers a re-check or serves a call.

        Holds ``self._lock`` so the write cannot race with ``reload_config``
        popping the instance dict.

        Args:
            instance_id: The instance that failed
            error: Error message
            held: The semaphore the failed call ran under. When the id has another one by
                now, the call ran on the instance that was replaced, and its error says
                nothing about this one.
        """
        async with self._lock:
            if held is not None and self._semaphores.get(instance_id) is not held:
                logger.info(
                    "load_balancer_error_of_replaced_instance_ignored",
                    instance_id=instance_id,
                    error=error,
                )
                return
            if instance_id in self._instances:
                self._next_recheck[instance_id] = time.monotonic() + self._recheck_interval
                self._write_health(instance_id, healthy=False, error=error)
                logger.warning(
                    "load_balancer_instance_marked_unhealthy",
                    instance_id=instance_id,
                    error=error,
                )


# Global singleton instance (double-checked locking guards first-init from
# concurrent callers like cortex startup + neuron worker boot)
_global_load_balancer: OllamaLoadBalancer | None = None
_global_load_balancer_lock = threading.Lock()


def get_ollama_load_balancer() -> OllamaLoadBalancer:
    """Get or create the global Ollama load balancer.

    Returns:
        Global OllamaLoadBalancer instance
    """
    global _global_load_balancer

    if _global_load_balancer is None:
        with _global_load_balancer_lock:
            if _global_load_balancer is None:
                _global_load_balancer = OllamaLoadBalancer()

    return _global_load_balancer


async def reload_load_balancer_config(
    llm_settings: LLMSettings,
    drain_max_wait: int,
    drain_check_interval: float,
) -> None:
    """Reload the global load balancer configuration.

    Args:
        llm_settings: LLMSettings object with updated configuration.
        drain_max_wait: Max seconds to wait when draining an instance.
        drain_check_interval: Seconds between drain checks.
    """
    balancer = get_ollama_load_balancer()
    balancer.configure_drain(max_wait=drain_max_wait, check_interval=drain_check_interval)
    await balancer.reload_config(llm_settings)
