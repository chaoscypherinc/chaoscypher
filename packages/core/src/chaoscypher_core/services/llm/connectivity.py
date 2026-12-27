# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Async cloud-LLM connectivity probes.

The settings page's "Test Connection" button (/settings/llm/verify) and the
CLI setup wizard both ask these. Each probe lists the provider's models: that
needs a working key, costs nothing, and names no model that could be retired.
The verify gate itself is real-time as of 2026-05-22 — see
:func:`chaoscypher_core.services.llm.health.get_llm_health`.

Returns ``(success: bool, message: str)`` per call so callers can
surface a user-actionable error without needing to interpret
provider-specific HTTP responses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import httpx

from chaoscypher_core.constants import ANTHROPIC_API_BASE, GEMINI_API_BASE, OPENAI_BASE_URL


if TYPE_CHECKING:
    from collections.abc import Mapping


# Timeouts are intentionally tight — a verify call should fail fast
# rather than dragging the user through a 30s wait for an obviously
# wrong key. Network blips can fail false-negative; the user can
# click Test again.
_VERIFY_TIMEOUT_SECONDS: Final[float] = 10.0


UNSENDABLE_KEY_MESSAGE: Final = (
    "This key was not sent: it has a line break, a space at an end, or a character that is "
    "not a plain English letter, digit or sign. Copy it again."
)


async def _probe(
    url: str,
    api_key: str,
    headers: Mapping[str, str],
    *,
    timeout: float,
    refused: tuple[int, ...] = (401,),
) -> tuple[bool, str]:
    """Ask ``url`` once and say what the answer means for ``api_key``.

    A redirect is not followed: the key goes to the server named and nowhere else.
    A key no header can carry is refused first: httpx raises on some, and its
    error quotes the others.

    Args:
        url: The models list of the server the key is for.
        api_key: The key ``headers`` carries.
        headers: What carries the key; never the URL, which httpx's errors quote.
        timeout: Seconds to wait.
        refused: The statuses this provider answers a bad key with.
    """
    if not (api_key.isascii() and api_key.isprintable() and api_key == api_key.strip()):
        return False, UNSENDABLE_KEY_MESSAGE
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.get(url, headers=headers)
    except httpx.TimeoutException:
        return False, "Connection timed out"
    except httpx.HTTPError as exc:
        return False, f"Network error: {exc}"

    if response.status_code == 200:
        return True, "API key valid"
    if response.status_code in refused:
        return False, "Invalid API key"
    return False, f"Unexpected status: {response.status_code}"


async def verify_openai_key(
    api_key: str,
    *,
    base_url: str | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = _VERIFY_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Probe the models list of the server the key is for.

    A person's own OpenAI-compatible server is asked itself, never ``api.openai.com``.

    Args:
        api_key: The key to probe with.
        base_url: ``llm.openai_base_url``; unset means OpenAI itself.
        headers: ``llm.openai_default_headers``, sent as every real call sends them.
        timeout: Seconds to wait.
    """
    server = (base_url or OPENAI_BASE_URL).rstrip("/")
    return await _probe(
        f"{server}/models",
        api_key,
        {"Authorization": f"Bearer {api_key}", **(headers or {})},
        timeout=timeout,
    )


async def verify_anthropic_key(
    api_key: str, *, timeout: float = _VERIFY_TIMEOUT_SECONDS
) -> tuple[bool, str]:
    """Probe Anthropic's models list with ``api_key``."""
    return await _probe(
        f"{ANTHROPIC_API_BASE}/v1/models",
        api_key,
        {"x-api-key": api_key, "anthropic-version": "2023-06-01"},
        timeout=timeout,
    )


async def verify_gemini_key(
    api_key: str, *, timeout: float = _VERIFY_TIMEOUT_SECONDS
) -> tuple[bool, str]:
    """Probe Gemini's models list with ``api_key``."""
    return await _probe(
        f"{GEMINI_API_BASE}/v1beta/models",
        api_key,
        {"x-goog-api-key": api_key},
        timeout=timeout,
        refused=(400, 401, 403),
    )


CLOUD_PROVIDERS: Final[frozenset[str]] = frozenset({"openai", "anthropic", "gemini"})


async def verify_cloud_key(
    provider: str,
    api_key: str,
    *,
    openai_base_url: str | None = None,
    openai_headers: Mapping[str, str] | None = None,
) -> tuple[bool, str]:
    """Dispatch to the per-provider verify function for cloud providers.

    Args:
        provider: ``"openai"`` | ``"anthropic"`` | ``"gemini"``.
        api_key: Cloud API key to probe with.
        openai_base_url: The server an ``openai`` key is for; unset means OpenAI itself.
        openai_headers: The extra headers that server is sent.

    Returns:
        ``(success, message)`` from the underlying provider call.

    Raises:
        ValidationError: If ``provider`` is not a recognised cloud provider.
    """
    from chaoscypher_core.exceptions import ValidationError

    if provider == "openai":
        return await verify_openai_key(api_key, base_url=openai_base_url, headers=openai_headers)
    if provider == "anthropic":
        return await verify_anthropic_key(api_key)
    if provider == "gemini":
        return await verify_gemini_key(api_key)
    msg = f"Unknown cloud provider: {provider!r} (expected one of {sorted(CLOUD_PROVIDERS)})"
    raise ValidationError(msg, field="provider")


__all__ = [
    "CLOUD_PROVIDERS",
    "UNSENDABLE_KEY_MESSAGE",
    "verify_anthropic_key",
    "verify_cloud_key",
    "verify_gemini_key",
    "verify_openai_key",
]
