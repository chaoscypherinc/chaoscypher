# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Drain-iteration injection for ``OllamaLoadBalancer``.

Verifies the Tier-2 settings-injection contract:

* ``OllamaLoadBalancer(drain_max_iterations=N)`` stores ``N`` as the drain
  ceiling without reading any app-config singleton.
* ``OllamaLoadBalancer()`` (no args) waits ten times.
* ``configure_drain`` still overrides whatever the constructor seeded.

These tests run the *real* ``__init__`` (no ``__new__`` bypass) so a
regression that re-introduces a ``get_settings()`` read at construction
time would surface here.
"""

from __future__ import annotations

from chaoscypher_core.adapters.llm.load_balancer import OllamaLoadBalancer


def test_default_constructor() -> None:
    """The worker sets it from ``timeouts.instance_drain_max_wait`` afterwards."""
    assert OllamaLoadBalancer()._drain_max_wait == 10


def test_injected_drain_max_iterations_is_stored() -> None:
    """An explicit drain_max_iterations overrides the default."""
    bal = OllamaLoadBalancer(drain_max_iterations=3)
    assert bal._drain_max_wait == 3


def test_injected_zero_is_not_treated_as_unset() -> None:
    """Passing 0 must be honored, not silently replaced by the default."""
    bal = OllamaLoadBalancer(drain_max_iterations=0)
    assert bal._drain_max_wait == 0


def test_configure_drain_still_overrides_constructor_value() -> None:
    """configure_drain replaces the constructor-seeded drain ceiling."""
    bal = OllamaLoadBalancer(drain_max_iterations=7)
    bal.configure_drain(max_wait=99, check_interval=0.25)
    assert bal._drain_max_wait == 99
    assert bal._drain_check_interval == 0.25
