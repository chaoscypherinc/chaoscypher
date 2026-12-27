# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Where a request comes from, read once for the access check and the setup code."""

from __future__ import annotations

from typing import TYPE_CHECKING

from starlette.datastructures import Headers

from chaoscypher_core.utils.network_access import (
    Caller,
    NetworkAccess,
    Surroundings,
    read_caller,
    refusal,
)
from chaoscypher_cortex.shared.auth.dependencies import has_valid_edge_token


if TYPE_CHECKING:
    from starlette.types import Scope

    from chaoscypher_core.app_config import SecuritySettings, Settings


def caller_of(scope: Scope, settings: Settings) -> Caller:
    """The caller of an HTTP or WebSocket request.

    ``dev_mode`` does not count as our nginx here (it does in ``client_ip``): believing a
    header would let its sender pick the address this is decided by.
    """
    raw = Headers(scope=scope)
    # A header sent twice is read whole, so a second value cannot hide behind the first.
    headers = {name: ", ".join(raw.getlist(name)) for name in {key.lower() for key in raw}}
    peer = scope.get("client")
    # Asked only when the header is there: without a configured token the check logs an error.
    through_our_nginx = settings.local_auth.edge_auth_header in raw and has_valid_edge_token(
        raw, settings
    )
    return read_caller(peer[0] if peer else "unknown", headers, through_our_nginx=through_our_nginx)


def would_be_refused(caller: Caller, place: Surroundings, security: SecuritySettings) -> bool:
    """Whether this caller could not come back once ``security`` is in force."""
    return (
        refusal(
            caller,
            place,
            access=security.network_access,
            allowed_hosts=security.allowed_hosts,
            allow_external_access=security.allow_external_access,
        )
        is not None
    )


def would_lose_access(caller: Caller, place: Surroundings, settings: Settings) -> bool:
    """Whether this caller could not come back once only this computer may in."""
    only_here = {"network_access": NetworkAccess.THIS_COMPUTER, "allow_external_access": False}
    return would_be_refused(caller, place, settings.security.model_copy(update=only_here))


__all__ = ["caller_of", "would_be_refused", "would_lose_access"]
