# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""GET /api/v1/settings/public — operator-tunable config for the SPA.

Also hosts `/api/v1/settings/host` — auth-exempt, tells the setup wizard and
the Network access settings what is known about how this caller got here, so
they can warn before it locks itself out.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from chaoscypher_core.app_config import Settings, get_settings
from chaoscypher_core.utils.host_header import request_hostname
from chaoscypher_core.utils.network_access import Surroundings, is_loopback, read_surroundings
from chaoscypher_cortex.features.settings_public.models import AccessHint, PublicSettings
from chaoscypher_cortex.features.settings_public.service import build_public_settings
from chaoscypher_cortex.shared.network_access import caller_of, would_lose_access


router = APIRouter(prefix="/api/v1/settings", tags=["settings-public"])


@router.get(
    "/public",
    response_model=PublicSettings,
    summary="Operator-tunable config exposed to the SPA",
    description=(
        "Returns the subset of `Settings` that the SPA needs to render UI and "
        "make API calls with the correct defaults (page sizes, polling intervals, "
        "upload timeouts, recovery thresholds, validation limits). Never includes "
        "secrets. Reachable without auth so the SPA can render the login screen."
    ),
)
async def get_public_settings(
    settings: Annotated[Settings, Depends(get_settings)],
) -> PublicSettings:
    """Return the public settings DTO."""
    return build_public_settings(settings)


@router.get(
    "/host",
    response_model=AccessHint,
    summary="How this caller reached the server",
    description=(
        "Returns the hostname the client used, whether that is a loopback address, whether "
        "the server runs in a container and on which side its port is published (as the "
        "start command states it), and whether this caller would lose access with 'only "
        "this computer'. Auth-exempt: the setup wizard asks before an account exists."
    ),
)
async def get_access_hint(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    place: Annotated[Surroundings, Depends(read_surroundings)],
) -> AccessHint:
    """Return what is known about how the current request got here."""
    hostname = request_hostname(request.headers.get("host", ""))
    return AccessHint(
        request_host=hostname,
        is_loopback=is_loopback(hostname),
        in_container=place.container,
        published_on=place.published_on,
        would_lose_access=would_lose_access(caller_of(request.scope, settings), place, settings),
    )
