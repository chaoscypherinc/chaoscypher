# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Single-user local auth primitives (credentials file + session cookies + API keys)."""

from chaoscypher_core.services.local_auth.api_key_lookup import resolve_api_key
from chaoscypher_core.services.local_auth.api_keys import (
    API_KEY_PREFIX,
    compute_api_key_selector,
    generate_api_key,
    generate_selector_secret,
    hash_api_key,
    verify_api_key,
)
from chaoscypher_core.services.local_auth.credentials import (
    ApiKeyRecord,
    CredentialsData,
    CredentialsFile,
    UserRecord,
)
from chaoscypher_core.services.local_auth.errors import (
    ApiKeyNotFound,
    CorruptCredentialsFile,
    CredentialsAlreadyInitialized,
    CredentialsNotInitialized,
    InvalidPassword,
    InvalidSessionCookie,
    LocalAuthError,
    UsernameMismatch,
)
from chaoscypher_core.services.local_auth.session import (
    SessionPayload,
    decode_session,
    encode_session,
)
from chaoscypher_core.services.local_auth.setup_code import (
    SETUP_CODE_ENV,
    SetupCode,
    announce,
)


__all__ = [
    "API_KEY_PREFIX",
    "SETUP_CODE_ENV",
    "ApiKeyNotFound",
    "ApiKeyRecord",
    "CorruptCredentialsFile",
    "CredentialsAlreadyInitialized",
    "CredentialsData",
    "CredentialsFile",
    "CredentialsNotInitialized",
    "InvalidPassword",
    "InvalidSessionCookie",
    "LocalAuthError",
    "SessionPayload",
    "SetupCode",
    "UserRecord",
    "UsernameMismatch",
    "announce",
    "compute_api_key_selector",
    "decode_session",
    "encode_session",
    "generate_api_key",
    "generate_selector_secret",
    "hash_api_key",
    "resolve_api_key",
    "verify_api_key",
]
