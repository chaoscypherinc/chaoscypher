# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""DTOs for local auth."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, SecretStr

from chaoscypher_core import policy
from chaoscypher_core.utils.network_access import NetworkAccess


class AuthStatusResponse(BaseModel):
    """Current auth state: whether setup is needed, whether the caller is authenticated."""

    setup_needed: bool
    authenticated: bool
    username: str | None = None
    setup_code_needed: bool = False
    """Whether this caller must give the setup code to create the account."""


class SetupRequest(BaseModel):
    """First-run admin setup payload.

    ``network_access`` has no default: whoever creates the account says who may reach the
    installation, a script too.
    """

    username: str = Field(
        min_length=policy.USERNAME_MIN_LENGTH,
        max_length=policy.USERNAME_MAX_LENGTH,
    )
    password: SecretStr = Field(
        min_length=policy.PASSWORD_MIN_LENGTH,
        max_length=policy.PASSWORD_MAX_LENGTH,
    )
    network_access: Literal[NetworkAccess.THIS_COMPUTER, NetworkAccess.HOME_NETWORK] = Field(
        description="Who may reach this installation: only this computer, or the home network."
    )
    accept_losing_access: bool = Field(
        default=False,
        description=(
            "Needed with 'this_computer' when the caller itself could not come back afterwards."
        ),
    )
    setup_code: SecretStr | None = Field(
        default=None,
        max_length=policy.PASSWORD_MAX_LENGTH,
        description="The one-time code from the server's log, when the status asks for it.",
    )


class LoginRequest(BaseModel):
    """Password login payload."""

    username: str
    password: SecretStr


class ChangePasswordRequest(BaseModel):
    """Rotate the admin password."""

    old_password: SecretStr
    new_password: SecretStr = Field(
        min_length=policy.PASSWORD_MIN_LENGTH,
        max_length=policy.PASSWORD_MAX_LENGTH,
    )


class ChangeUsernameRequest(BaseModel):
    """Rename the admin account (password required)."""

    password: SecretStr
    new_username: str = Field(
        min_length=policy.USERNAME_MIN_LENGTH,
        max_length=policy.USERNAME_MAX_LENGTH,
    )


class UserResponse(BaseModel):
    """Minimal "who am I" response."""

    username: str


class ApiKeyCreateRequest(BaseModel):
    """Mint a new API key with a human-readable label."""

    name: str = Field(min_length=1, max_length=policy.API_KEY_NAME_MAX_LENGTH)


class ApiKeyCreateResponse(BaseModel):
    """Response for a freshly minted API key — includes plaintext key shown ONCE."""

    id: str
    name: str
    key: str
    created_at: str


class ApiKeyListItem(BaseModel):
    """Safe API key listing (no secret material)."""

    id: str
    name: str
    created_at: str
    last_used_at: str | None
