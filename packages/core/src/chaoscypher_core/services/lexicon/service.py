# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Lexicon Service - High-level lexicon operations with credential management.

Provides a service layer that wraps LexiconClient with:
- Automatic credential persistence
- Pydantic model conversion
- Consistent error handling

Used by both CLI and Cortex for lexicon operations.

Example:
    from chaoscypher_core.services.lexicon import (
        LexiconService,
        LexiconSearchRequest,
        SettingsLexiconStorage,
    )

    service = LexiconService(SettingsLexiconStorage())

    # Search packages
    results = await service.search(LexiconSearchRequest(query="medical"))
    for pkg in results.packages:
        print(f"{pkg.full_name}: {pkg.description}")
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import structlog
from pydantic import SecretStr

from chaoscypher_core.services.lexicon.client import (
    AuthConfig,
    LexiconClient,
    LexiconClientError,
    LexiconPlainHttpError,
    LexiconSignInError,
    PackageInfo,
    UploadResult,
    readable_answer,
    refuse_plain_http,
)
from chaoscypher_core.services.lexicon.models import (
    LexiconAuthConfig,
    LexiconAuthResponse,
    LexiconAuthStatus,
    LexiconDeviceCodeRequest,
    LexiconDeviceCodeResponse,
    LexiconDownloadRequest,
    LexiconLoginRequest,
    LexiconPackageInfo,
    LexiconPollRequest,
    LexiconSearchRequest,
    LexiconSearchResponse,
    LexiconTokenRequest,
    LexiconUploadRequest,
    LexiconUploadResponse,
)


if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from chaoscypher_core.services.lexicon.storage import LexiconCredentialStorage

logger = structlog.get_logger(__name__)


def environment_token_note(storage: LexiconCredentialStorage, token: str) -> str | None:
    """What to say after a sign-in when an environment variable's token stays in use.

    Args:
        storage: Where the sign-in was stored.
        token: The token it brought.
    """
    in_use = storage.load_credentials()
    if in_use is None or in_use.token is None or in_use.token.get_secret_value() == token:
        return None
    return (
        "An environment variable sets a hub token, and that one stays in use. "
        "Remove it to use this sign-in."
    )


def _auth_config_to_pydantic(auth: AuthConfig) -> LexiconAuthConfig:
    """Convert dataclass AuthConfig to Pydantic LexiconAuthConfig.

    Args:
        auth: Dataclass auth config.

    Returns:
        Pydantic auth config.
    """
    return LexiconAuthConfig(
        token=SecretStr(auth.token) if auth.token else None,
        refresh_token=SecretStr(auth.refresh_token) if auth.refresh_token else None,
        expires_at=auth.expires_at,
        username=auth.username,
    )


def _pydantic_to_auth_config(auth: LexiconAuthConfig) -> AuthConfig:
    """Convert Pydantic LexiconAuthConfig to dataclass AuthConfig.

    Args:
        auth: Pydantic auth config.

    Returns:
        Dataclass auth config.
    """
    return AuthConfig(
        token=auth.token.get_secret_value() if auth.token else None,
        refresh_token=auth.refresh_token.get_secret_value() if auth.refresh_token else None,
        expires_at=auth.expires_at,
        username=auth.username,
        hub=auth.signed_in_hub,
    )


def _package_info_to_pydantic(info: PackageInfo) -> LexiconPackageInfo:
    """Convert dataclass PackageInfo to Pydantic LexiconPackageInfo.

    Args:
        info: Dataclass package info.

    Returns:
        Pydantic package info.
    """
    return LexiconPackageInfo(
        id=info.id,
        name=info.name,
        description=info.description,
        owner_username=info.owner_username,
        owner_name=info.owner_name,
        owner_id=info.owner_id,
        is_public=info.is_public,
        star_count=info.star_count,
        version_count=info.version_count,
        download_count=info.download_count,
        created_at=info.created_at,
        updated_at=info.updated_at,
        conformance_classes=info.conformance_classes,
        is_signed=info.is_signed,
    )


def _upload_result_to_pydantic(result: UploadResult) -> LexiconUploadResponse:
    """Convert dataclass UploadResult to Pydantic LexiconUploadResponse.

    Args:
        result: Dataclass upload job envelope.

    Returns:
        Pydantic upload job envelope.
    """
    return LexiconUploadResponse(
        job_id=result.job_id,
        status=result.status,
        message=result.message,
    )


class LexiconService:
    """High-level hub operations with credential management.

    Wraps LexiconClient with:
    - Automatic credential persistence via storage protocol
    - Pydantic model input/output for type safety
    - Consistent error handling and logging

    This service is used by both CLI and Cortex for hub operations.
    The storage backend determines where credentials are persisted.

    Attributes:
        storage: Credential storage backend.

    Example:
        service = LexiconService(SettingsLexiconStorage())
    """

    def __init__(self, storage: LexiconCredentialStorage) -> None:
        """Initialize lexicon service.

        Args:
            storage: Credential storage backend.
        """
        self.storage = storage

    @asynccontextmanager
    async def _hub(self) -> AsyncIterator[LexiconClient]:
        """A client for the configured hub, with the stored token while it is valid.

        An expired token is not sent; what is public still works without it. One that
        the hub refuses is marked, so that the status asks for a new sign-in.

        Raises:
            LexiconSignInError: The hub wants a sign-in for what was asked.
        """
        creds = await asyncio.to_thread(self.storage.load_credentials)
        address = await self._address(None)
        auth = _pydantic_to_auth_config(creds) if creds and creds.is_authenticated else None
        try:
            async with LexiconClient(base_url=address, auth=auth) as client:
                yield client
        except LexiconSignInError as exc:
            if auth and auth.token:
                await asyncio.to_thread(self.storage.expire_credentials, auth.token)
            elif creds:
                raise LexiconSignInError(had_token=True) from exc
            raise

    async def _address(self, lexicon_url: str | None) -> str:
        """The hub a request names, or the one in the settings."""
        if lexicon_url:
            return lexicon_url
        return await asyncio.to_thread(self.storage.get_lexicon_url)

    def _keep(self, lexicon_url: str, auth: LexiconAuthConfig, message: str) -> LexiconAuthResponse:
        """Store a sign-in; the answer about it."""
        self.storage.save_credentials(lexicon_url, auth)
        return LexiconAuthResponse(
            success=True,
            username=auth.username,
            lexicon_url=lexicon_url,
            message=message,
            note=environment_token_note(
                self.storage, auth.token.get_secret_value() if auth.token else ""
            ),
        )

    # =========================================================================
    # Auth Operations
    # =========================================================================

    async def request_device_code(
        self, request: LexiconDeviceCodeRequest
    ) -> LexiconDeviceCodeResponse:
        """Initiate device authorization flow.

        Starts OAuth 2.0 Device Authorization Grant. The response contains
        codes for the user to complete authentication in a browser.

        Args:
            request: Device code request parameters.

        Returns:
            Device code response with codes and verification URL.

        Raises:
            LexiconClientError: On request failure.
        """
        lexicon_url = await self._address(request.lexicon_url)
        async with LexiconClient(base_url=lexicon_url) as client:
            response = await client.request_device_code(
                client_id=request.client_id,
                scope=request.scope,
            )

        logger.info(
            "device_code_requested",
            lexicon_url=lexicon_url,
            verification_uri=response.verification_uri,
        )

        return LexiconDeviceCodeResponse(
            device_code=response.device_code,
            user_code=response.user_code,
            verification_uri=response.verification_uri,
            verification_uri_complete=response.verification_uri_complete,
            expires_in=response.expires_in,
            interval=response.interval,
        )

    async def poll_device_token(self, request: LexiconPollRequest) -> LexiconAuthResponse:
        """Poll for device token (single poll, non-blocking).

        Performs a single poll to check if user has completed authentication.
        Returns immediately with success or pending status.

        For blocking poll until completion, use poll_device_token_blocking.

        Args:
            request: Poll request parameters.

        Returns:
            Auth response with success status.

        Raises:
            LexiconClientError: On request failure or access denied.
        """
        lexicon_url = await self._address(request.lexicon_url)
        async with LexiconClient(base_url=lexicon_url) as client:
            try:
                # Single poll attempt
                response = await client.post(
                    "/auth/device/token",
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "device_code": request.device_code,
                        "client_id": request.client_id,
                    },
                )

                # Success - save credentials
                auth = _auth_config_to_pydantic(AuthConfig.from_answer(response))
                answer = await asyncio.to_thread(
                    self._keep, lexicon_url, auth, "Successfully authenticated"
                )

                logger.info(
                    "device_auth_success",
                    lexicon_url=lexicon_url,
                    username=auth.username,
                )

                return answer

            except LexiconClientError as e:
                error_code = e.details.get("error", "")

                if error_code == "authorization_pending":
                    return LexiconAuthResponse(
                        success=False,
                        username=None,
                        lexicon_url=lexicon_url,
                        message="Authorization pending - user has not completed auth",
                    )
                if error_code == "slow_down":
                    return LexiconAuthResponse(
                        success=False,
                        username=None,
                        lexicon_url=lexicon_url,
                        message="Slow down - poll less frequently",
                    )
                # Remap the RFC 8628 terminal errors to distinct HTTP statuses,
                # mirroring client.poll_device_token — the raw upstream status
                # is 400, which the API layer would collapse to 503 and the UI
                # would keep polling forever instead of surfacing expiry.
                if error_code == "expired_token":
                    raise LexiconClientError(
                        status_code=410,
                        message="Device code expired. Please restart login.",
                        details={"error": error_code},
                    ) from e
                if error_code == "access_denied":
                    raise LexiconClientError(
                        status_code=403,
                        message="Access denied by user.",
                        details={"error": error_code},
                    ) from e
                # Unknown error - re-raise
                raise

    async def poll_device_token_blocking(
        self,
        request: LexiconPollRequest,
        *,
        timeout: float | None = None,
        interval: float = 5.0,
    ) -> LexiconAuthResponse:
        """Poll for device token until completion (blocking).

        Continuously polls until user completes authentication or timeout.
        Use this for CLI interactive flows.

        Args:
            request: Poll request parameters.
            timeout: Maximum seconds to poll (None = 15 minutes).
            interval: Seconds between poll attempts.

        Returns:
            Auth response with success status.

        Raises:
            LexiconClientError: On expired code, denied access, or timeout.
        """
        lexicon_url = await self._address(request.lexicon_url)
        async with LexiconClient(base_url=lexicon_url) as client:
            auth = await client.poll_device_token(
                device_code=request.device_code,
                client_id=request.client_id,
                timeout=timeout,
                interval=interval,
            )

        # Save credentials
        answer = await asyncio.to_thread(
            self._keep, lexicon_url, _auth_config_to_pydantic(auth), "Successfully authenticated"
        )

        logger.info(
            "device_auth_success",
            lexicon_url=lexicon_url,
            username=auth.username,
        )

        return answer

    async def login(self, request: LexiconLoginRequest) -> LexiconAuthResponse:
        """Login with username and password.

        Authenticates with hub using credentials and saves the returned token.

        Args:
            request: Login request with credentials.

        Returns:
            Auth response with success status.

        Raises:
            LexiconClientError: On authentication failure.
        """
        lexicon_url = await self._address(request.lexicon_url)
        async with LexiconClient(base_url=lexicon_url) as client:
            auth = await client.login(request.username, request.password.get_secret_value())

        # Save credentials
        answer = await asyncio.to_thread(
            self._keep, lexicon_url, _auth_config_to_pydantic(auth), "Successfully logged in"
        )

        logger.info(
            "login_success",
            lexicon_url=lexicon_url,
            username=auth.username,
        )

        return answer

    def set_token(self, request: LexiconTokenRequest) -> LexiconAuthResponse:
        """Set token directly.

        Used for CI/automation scenarios where token is provided directly.

        Args:
            request: Token request with JWT.

        Returns:
            Auth response with success status.

        Raises:
            LexiconPlainHttpError: The token would be sent unencrypted over the internet.
        """
        lexicon_url = request.lexicon_url or self.storage.get_lexicon_url()
        refuse_plain_http(lexicon_url)
        auth = LexiconAuthConfig(
            token=request.token,
            username=request.username,
        )
        answer = self._keep(lexicon_url, auth, "Token saved successfully")

        logger.info(
            "token_set",
            lexicon_url=lexicon_url,
            username=request.username,
        )

        return answer

    def logout(self) -> LexiconAuthResponse:
        """Clear stored credentials.

        The hub has no known call that ends a token, so it stays valid there until it
        expires.

        Returns:
            Auth response confirming logout. ``success`` is false when an environment
            variable still sets a token.
        """
        lexicon_url = self.storage.get_lexicon_url()
        self.storage.clear_credentials()
        signed_out = self.storage.load_credentials() is None

        logger.info("logout_done", success=signed_out)

        return LexiconAuthResponse(
            success=signed_out,
            username=None,
            lexicon_url=lexicon_url,
            message=(
                "Successfully logged out"
                if signed_out
                else "An environment variable still sets a hub token. Remove it to sign out."
            ),
        )

    def get_auth_status(self) -> LexiconAuthStatus:
        """Get current authentication status.

        Returns:
            Current auth status.
        """
        creds = self.storage.load_credentials()
        lexicon_url = self.storage.get_lexicon_url()

        return LexiconAuthStatus(
            authenticated=creds.is_authenticated if creds else False,
            username=creds.username if creds else None,
            lexicon_url=lexicon_url,
            token_present=creds is not None and creds.token is not None,
            note=self._why_not_sent(lexicon_url) if creds and creds.is_authenticated else None,
        )

    @staticmethod
    def _why_not_sent(lexicon_url: str) -> str | None:
        """Why a token that is there is not sent to the hub, if it is not."""
        try:
            refuse_plain_http(lexicon_url)
        except LexiconPlainHttpError as exc:
            return f"Your sign-in is not sent to the hub. {exc.message}"
        return None

    # =========================================================================
    # Package Operations
    # =========================================================================

    async def search(self, request: LexiconSearchRequest) -> LexiconSearchResponse:
        """Search for packages on lexicon.

        Args:
            request: Search request with query and filters.

        Returns:
            Search response with matching packages.

        Raises:
            LexiconClientError: On request failure.
        """
        async with self._hub() as client:
            packages, total = await client.search(
                query=request.query,
                page=request.page,
                limit=request.limit,
                sort_by=request.sort_by,
                is_public=request.is_public,
                owner_id=request.owner_id,
                conformance_class=request.conformance_class,
            )

        with readable_answer():
            return LexiconSearchResponse(
                packages=[_package_info_to_pydantic(p) for p in packages],
                total=total,
                page=request.page,
                limit=request.limit,
            )

    async def get_package_info(self, owner_username: str, repo_name: str) -> LexiconPackageInfo:
        """Get package metadata.

        Args:
            owner_username: Package owner's username.
            repo_name: Repository/package name.

        Returns:
            Package metadata.

        Raises:
            LexiconClientError: On request failure or package not found.
        """
        async with self._hub() as client:
            info = await client.get_package_info(owner_username, repo_name)

        with readable_answer():
            return _package_info_to_pydantic(info)

    async def download(self, request: LexiconDownloadRequest) -> bytes:
        """Download package archive.

        Args:
            request: Download request with owner, repo name, and version.

        Returns:
            Archive bytes (.ccx content).

        Raises:
            LexiconClientError: On download failure or package not found.
        """
        async with self._hub() as client:
            archive = await client.download(
                owner_username=request.owner_username,
                repo_name=request.repo_name,
                version=request.version,
            )

        logger.info(
            "package_downloaded",
            package=f"{request.owner_username}/{request.repo_name}",
            version=request.version,
            size=len(archive),
        )

        return archive

    async def upload(
        self, archive_data: bytes, request: LexiconUploadRequest
    ) -> LexiconUploadResponse:
        """Upload package archive.

        Under the CCX 3.0 hub contract the upload is processed
        asynchronously, so this returns the queued job envelope (job id +
        status), not the final package metadata.

        Args:
            archive_data: Archive bytes (.ccx content).
            request: Upload request with metadata.

        Returns:
            The queued upload job envelope.

        Raises:
            LexiconClientError: On upload failure or validation error.
        """
        async with self._hub() as client:
            result = await client.upload(
                archive_data=archive_data,
                public=request.public,
                message=request.message,
            )

        logger.info(
            "package_upload_queued",
            job_id=result.job_id,
            status=result.status,
            public=request.public,
        )

        return _upload_result_to_pydantic(result)


__all__ = ["LexiconService"]
