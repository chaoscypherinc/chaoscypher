# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Lexicon Client - HTTP client for Lexicon API.

Provides a robust HTTP client with retry logic, authentication,
and structured error handling for lexicon API interactions.

This client is framework-agnostic and can be used by CLI, Cortex, or Neuron.
Authentication tokens are managed externally (storage is caller's responsibility).

Example:
    from chaoscypher_core.services.lexicon import LexiconClient, AuthConfig

    # Create client with auth
    auth = AuthConfig(token="jwt-token")
    client = LexiconClient(auth=auth)

    # Search packages
    results = await client.search("medical")

    # Download package
    archive = await client.download("john", "medical", "1.0.0")
"""

from __future__ import annotations

import asyncio
import os
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
import structlog

from chaoscypher_core.exceptions import ExternalServiceError
from chaoscypher_core.services.lexicon.models import expiry_of
from chaoscypher_core.settings import hub_address, same_hub
from chaoscypher_core.utils.checked_http import checked_client
from chaoscypher_core.utils.url_safety import LEXICON_URL_SETTING, leads_to_the_internet


if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

logger = structlog.get_logger(__name__)

# API path suffix appended to base URL when constructing the full API URL
_API_PATH = os.environ.get("LEXICON_API_PATH", "/api/v1")


class LexiconClientError(ExternalServiceError):
    """Hub API error with structured details.

    Attributes:
        status_code: HTTP status code.
        message: Error message.
        details: Additional error details.
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize hub client error.

        Args:
            status_code: HTTP status code.
            message: Error message.
            details: Additional error details.
        """
        # Copy so the caller's dict is not mutated by the status_code insert.
        error_details = dict(details) if details else {}
        error_details["status_code"] = status_code
        super().__init__(service_name="Lexicon", reason=message, details=error_details)
        # Preserve the raw message for callers that use e.message directly.
        self.message = message
        self.status_code = status_code


class LexiconSignInError(LexiconClientError):
    """The hub wants a sign-in: there is none, or it expired or was refused.

    Its message is ours, not the hub's, so it can be shown to a person as it is.
    """

    def __init__(self, *, had_token: bool) -> None:
        """Initialize the error.

        Args:
            had_token: Whether there was a token, so that the person has to sign in again.
        """
        self.had_token = had_token
        message = (
            "Your sign-in to the hub expired or was refused. Sign in again."
            if had_token
            else "Sign in to the hub first."
        )
        super().__init__(status_code=401, message=message)


class LexiconPlainHttpError(LexiconClientError):
    """A sign-in, password or token would cross the internet unencrypted.

    Its message is ours, so it can be shown to a person as it is.
    """

    def __init__(self) -> None:
        """Initialize the error."""
        super().__init__(
            status_code=400,
            message=(
                "The hub's address starts with http:// and leads over the internet, so "
                "a sign-in would travel unencrypted. Use its https:// address."
            ),
        )


class LexiconAnswerError(LexiconClientError):
    """The hub answered with something that is no answer: a redirect, or unreadable content.

    Its message is ours and holds nothing of the answer.
    """

    def __init__(
        self,
        message: str = "The hub's answer cannot be read.",
        *,
        status_code: int = 502,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Initialize the error."""
        super().__init__(status_code=status_code, message=message, details=details)


def refuse_plain_http(hub_url: str) -> None:
    """Refuse a hub to which a secret would travel over the internet unencrypted.

    May ask the name server: not for an event loop.

    Raises:
        LexiconPlainHttpError: The address is ``http://``, and its host is neither this
            computer nor in a private network.
    """
    if not hub_url.lower().startswith("https://") and leads_to_the_internet(hub_url):
        raise LexiconPlainHttpError


@contextmanager
def readable_answer(message: str = "The hub's answer cannot be read.") -> Iterator[None]:
    """Turn a failure to read the hub's answer into one plain error.

    For the lines that take values out of an answer, and for nothing else. The failure
    may quote a token, so only its type is logged.

    Args:
        message: What to tell the person then.

    Raises:
        LexiconAnswerError: The answer has not the expected form.
    """
    problem = ""
    try:
        yield
    except LexiconClientError:
        raise
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
        problem = type(exc).__name__
    if problem:
        logger.warning("lexicon_answer_not_read", error_type=problem)
        raise LexiconAnswerError(message)


def _text(value: Any) -> str | None:
    """A text or nothing, as a hub's answer has it."""
    if value is not None and not isinstance(value, str):
        raise TypeError
    return value


def _refuse_redirect(response: httpx.Response) -> None:
    """Refuse an answer that is neither a success nor an error.

    A redirect is not followed: it could lead a token, or this server, anywhere.
    """
    if not 200 <= response.status_code < 300:
        msg = f"The hub answered with a redirect ({response.status_code}), which is not followed."
        raise LexiconAnswerError(msg)


def _hub_error(response: httpx.Response, fallback: str) -> LexiconClientError:
    """The error in a hub's answer, as far as it can be read."""
    message: Any = None
    details: Any = None
    try:
        data = response.json()
        message, details = data.get("message"), data.get("details")
    except AttributeError, ValueError:
        pass
    return LexiconClientError(
        status_code=response.status_code,
        message=message if message and isinstance(message, str) else fallback,
        details=details if isinstance(details, dict) else None,
    )


def _unreachable(error: Exception) -> ExternalServiceError:
    """The hub gave no answer. The API makes a 503 of it."""
    return ExternalServiceError(service_name="Lexicon", reason=f"Lexicon unreachable: {error}")


@dataclass
class AuthConfig:
    """Authentication configuration for lexicon API, held in memory only.

    Attributes:
        token: JWT access token.
        refresh_token: Token for refreshing access.
        expires_at: Token expiration timestamp (ISO format).
        username: Authenticated username.
        hub: Address of the hub the token came from, if known. A client for another
            hub does not use the token.
    """

    token: str | None = field(default=None, repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: str | None = None
    username: str | None = None
    hub: str | None = None

    @classmethod
    def from_answer(cls, answer: dict[str, Any], *, username: str | None = None) -> AuthConfig:
        """The sign-in in a hub's answer.

        Args:
            answer: The answer, with the token as ``access_token`` or ``token``.
            username: Who signed in, when that is known already.

        Raises:
            LexiconAnswerError: The answer holds no token, or cannot be read.
        """
        with readable_answer():
            token = _text(answer.get("access_token") or answer.get("token"))
            auth = cls(
                token=token,
                refresh_token=_text(answer.get("refresh_token")),
                expires_at=expiry_of(answer),
                username=username or _text(answer.get("username")),
            )
        if not token:
            msg = "The hub's answer holds no token."
            raise LexiconAnswerError(msg)
        return auth

    @property
    def is_authenticated(self) -> bool:
        """Check if user has valid auth token."""
        return self.token is not None


@dataclass
class DeviceCodeResponse:
    """Response from device authorization request.

    This follows RFC 8628 (OAuth 2.0 Device Authorization Grant).

    Attributes:
        device_code: Code for polling token endpoint.
        user_code: Code user enters at verification URL.
        verification_uri: URL where user completes auth.
        verification_uri_complete: URL with code embedded (optional).
        expires_in: Seconds until codes expire.
        interval: Minimum polling interval in seconds.
    """

    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str | None = None
    expires_in: int = 900  # 15 minutes default
    interval: int = 5  # 5 seconds default

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeviceCodeResponse:
        """Create from API response dictionary.

        The addresses are opened in a browser, so only ``http(s)`` ones are taken.

        Raises:
            LexiconAnswerError: A code or the address is missing, or cannot be read.
        """
        with readable_answer():
            device_code, user_code = _text(data["device_code"]), _text(data["user_code"])
            address = _text(data["verification_uri"])
            complete = _text(data.get("verification_uri_complete"))
            if not device_code or not user_code or not address or not hub_address(address):
                raise ValueError
            return cls(
                device_code=device_code,
                user_code=user_code,
                verification_uri=address,
                verification_uri_complete=complete if complete and hub_address(complete) else None,
                expires_in=max(1, int(data.get("expires_in") or 900)),
                interval=max(1, int(data.get("interval") or 5)),
            )


@dataclass
class PackageInfo:
    """Package metadata from lexicon.

    Under the CCX 3.0 hub contract a package is no longer typed by a fixed
    ``package_type`` taxonomy; conformance is described instead by the set of
    CCX conformance classes the package satisfies (populated by
    ``get_package_info``, not by ``upload``).

    Attributes:
        id: Unique repository ID.
        name: Repository/package name.
        description: Package description.
        owner_username: Owner's username.
        owner_name: Owner's display name.
        owner_id: Owner's user ID.
        is_public: Public visibility.
        star_count: Number of stars.
        version_count: Number of published versions.
        download_count: Total downloads.
        created_at: Unix timestamp (ms).
        updated_at: Unix timestamp (ms).
        version: Package version (set when downloading specific version).
        conformance_classes: CCX conformance classes the package satisfies
            (None when the hub did not report them).
        is_signed: Whether the package is cryptographically signed
            (None when the hub did not report it).
    """

    id: str
    name: str
    owner_username: str
    description: str = ""
    owner_name: str = ""
    owner_id: str = ""
    is_public: bool = True
    star_count: int = 0
    version_count: int = 0
    download_count: int = 0
    created_at: int = 0
    updated_at: int = 0
    version: str = ""
    conformance_classes: list[str] | None = None
    is_signed: bool | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PackageInfo:
        """Create from API response dictionary."""
        return cls(
            id=data.get("id", ""),
            name=data.get("name", ""),
            description=data.get("description", ""),
            owner_username=data.get("ownerUsername", ""),
            owner_name=data.get("ownerName", ""),
            owner_id=data.get("ownerId", ""),
            is_public=data.get("isPublic", True),
            star_count=data.get("starCount", 0),
            version_count=data.get("versionCount", 0),
            download_count=data.get("downloadCount", 0),
            created_at=data.get("createdAt", 0),
            updated_at=data.get("updatedAt", 0),
            version=data.get("version", ""),
            conformance_classes=data.get("conformanceClasses"),
            is_signed=data.get("isSigned"),
        )

    @property
    def full_name(self) -> str:
        """Get full package name (owner/name)."""
        return f"{self.owner_username}/{self.name}"


@dataclass
class UploadResult:
    """Async job envelope returned by the CCX 3.0 hub upload endpoint.

    The hub processes uploaded packages asynchronously: the upload POST
    enqueues a job and returns ``202`` with the standard envelope
    ``{"data": {jobId, status, message}}`` (unwrapped by ``upload()`` before
    ``from_dict``), NOT the final ``PackageInfo``. Callers poll the hub job
    endpoint (out of band) for completion.

    Attributes:
        job_id: Identifier for the queued processing job.
        status: Job status reported by the hub (e.g. ``queued``).
        message: Human-readable status message from the hub.
    """

    job_id: str
    status: str
    message: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UploadResult:
        """Create from the hub job-envelope response dictionary."""
        return cls(
            job_id=data.get("jobId", ""),
            status=data.get("status", ""),
            message=data.get("message", ""),
        )


class LexiconClient:
    """HTTP client for Lexicon API.

    Provides authenticated HTTP requests with automatic retry logic,
    exponential backoff, and structured error handling.

    This client is framework-agnostic - it doesn't handle token storage.
    The caller is responsible for persisting and loading AuthConfig.

    Attributes:
        base_url: Lexicon API base URL.
        timeout: Request timeout in seconds.

    Example:
        async with LexiconClient() as client:
            await client.login("username", "password")
            packages = await client.search("medical")
    """

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
        upload_timeout: float | None = None,
        max_retries: int | None = None,
        retry_backoff: tuple[float, ...] | None = None,
        auth: AuthConfig | None = None,
    ) -> None:
        """Initialize lexicon API client.

        Args:
            base_url: Lexicon API base URL. Can be either the server URL
                (e.g., https://lexicon.chaoscypher.com) or the full API URL
                (e.g., https://lexicon.chaoscypher.com/api/v1). The API path will
                be appended automatically if not present. ``None``
                (default) reads ``settings.lexicon.url``.
            timeout: Default request timeout in seconds. ``None`` (default)
                reads ``settings.lexicon.timeout``.
            upload_timeout: Timeout for upload/download operations in seconds.
                ``None`` (default) reads ``settings.lexicon.upload_timeout``.
            max_retries: Total request attempts for failed requests. ``None``
                (default) reads ``settings.lexicon.max_retries``.
            retry_backoff: Exponential backoff delays in seconds for each retry.
                ``None`` (default) reads ``settings.lexicon.retry_backoff``.
            auth: Optional authentication configuration.
        """
        from chaoscypher_core.app_config import get_settings

        if base_url is None:
            base_url = get_settings().lexicon.url
        if timeout is None:
            timeout = float(get_settings().lexicon.timeout)
        if upload_timeout is None:
            upload_timeout = float(get_settings().lexicon.upload_timeout)
        if max_retries is None:
            max_retries = get_settings().lexicon.max_retries
        if retry_backoff is None:
            retry_backoff = tuple(get_settings().lexicon.retry_backoff)
        url = base_url.rstrip("/")
        # Ensure URL includes API path - append if not present
        if not url.endswith(_API_PATH.rstrip("/")):
            url = f"{url}{_API_PATH}"
        self.base_url = url
        self.timeout = timeout
        self.upload_timeout = upload_timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.auth = auth or AuthConfig()
        if self.auth.hub and not same_hub(self.auth.hub, url):
            # The address changed between reading it and reading the token.
            self.auth = AuthConfig()
        self._secret_may_travel: bool | None = None
        self._client: httpx.AsyncClient | None = None
        # Separate cached clients for download (follow_redirects=False) and
        # upload (multipart) operations. Each has its own timeout budget.
        self._download_client: httpx.AsyncClient | None = None
        self._upload_client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> LexiconClient:
        """Async context manager entry."""
        self._client = checked_client(LEXICON_URL_SETTING, timeout=self.timeout)
        return self

    async def __aexit__(self, *args: object) -> None:
        """Async context manager exit — closes every cached client."""
        for attr in ("_client", "_download_client", "_upload_client"):
            client = getattr(self, attr)
            if client is not None:
                await client.aclose()
                setattr(self, attr, None)

    def _get_general_client(self) -> httpx.AsyncClient:
        """Return a cached httpx client for general JSON API requests.

        Used as a fallback when the caller does not use the async context
        manager (i.e. ``self._client`` is ``None``). Timeout is sourced from
        ``self.timeout`` which was set from ``settings.lexicon.timeout`` by
        the constructor.
        """
        if self._client is None:
            self._client = checked_client(LEXICON_URL_SETTING, timeout=self.timeout)
        return self._client

    def _get_download_client(self) -> httpx.AsyncClient:
        """Return a cached httpx client for download operations.

        Uses ``upload_timeout`` as the per-request timeout budget and
        disables automatic redirect following so per-hop URL safety
        validation is preserved. No explicit ``max_connections`` limit —
        no settings key exists for it; httpx default (100) is used.
        """
        if self._download_client is None:
            self._download_client = checked_client(
                LEXICON_URL_SETTING,
                timeout=self.upload_timeout,
                follow_redirects=False,
            )
        return self._download_client

    def _get_upload_client(self) -> httpx.AsyncClient:
        """Return a cached httpx client for upload (multipart POST) operations.

        Uses ``upload_timeout`` as the per-request timeout budget. No
        explicit ``max_connections`` limit — no settings key exists for it.
        """
        if self._upload_client is None:
            self._upload_client = checked_client(LEXICON_URL_SETTING, timeout=self.upload_timeout)
        return self._upload_client

    async def _check_transport(self) -> None:
        """Before a sign-in, password or token is sent: not unencrypted over the internet.

        Raises:
            LexiconPlainHttpError: It would be.
            ExternalServiceError: The hub's name is not known, so nobody can tell.
        """
        if self.base_url.lower().startswith("https://") or self._secret_may_travel:
            return
        outside = await asyncio.to_thread(leads_to_the_internet, self.base_url)
        if outside is None:
            raise ExternalServiceError(
                service_name="Lexicon", reason="Lexicon unreachable: its host name was not found"
            )
        if outside:
            raise LexiconPlainHttpError
        self._secret_may_travel = True

    async def _bearer(self) -> tuple[dict[str, str], LexiconPlainHttpError | None]:
        """The header with the token, or why a token that is there stays here."""
        if not self.auth.is_authenticated:
            return {}, None
        try:
            await self._check_transport()
        except LexiconPlainHttpError as exc:
            logger.warning("lexicon_token_not_sent", reason="plain_http")
            return {}, exc
        return {"Authorization": f"Bearer {self.auth.token}"}, None

    def _get_headers(self) -> dict[str, str]:
        """The headers of every request."""
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "chaoscypher/1.0",
        }

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_data: Mapping[str, Any] | None = None,
        retry: bool = True,
    ) -> dict[str, Any]:
        """Make HTTP request with retry logic.

        Args:
            method: HTTP method (GET, POST, PUT, DELETE).
            endpoint: API endpoint (relative to base_url).
            params: Query parameters.
            json_data: JSON request body.
            retry: Enable retry with exponential backoff.

        Returns:
            JSON response as dictionary.

        Raises:
            LexiconClientError: On HTTP error or API error response.
            ExternalServiceError: On network error after retries (covers
                the "Lexicon not deployed" case so the cortex handler
                maps it to HTTP 503 instead of 500 with a stack trace).
            ExternalServiceError: Defensive fallback when retries exhaust with no
                captured error object (maps to HTTP 503).
        """
        url = f"{self.base_url}{endpoint}"
        is_sign_in = endpoint.startswith("/auth/")
        if is_sign_in:
            await self._check_transport()
        bearer, kept_back = await self._bearer()
        headers = {**self._get_headers(), **bearer}

        async def make_request() -> httpx.Response:
            """Issue the HTTP request using the pooled client when present."""
            active_client = self._client if self._client is not None else self._get_general_client()
            return await active_client.request(
                method,
                url,
                params=params,
                json=json_data,
                headers=headers,
            )

        last_error: Exception | None = None
        attempts = self.max_retries if retry else 1

        for attempt in range(attempts):
            try:
                response = await make_request()

                # On the sign-in calls themselves a 401 is about what was typed in.
                if response.status_code == 401 and not is_sign_in:
                    raise kept_back or LexiconSignInError(had_token=self.auth.is_authenticated)

                # Handle HTTP errors
                if response.status_code >= 400:
                    raise _hub_error(response, response.reason_phrase or "Unknown error")
                _refuse_redirect(response)

                # Return successful response
                if response.status_code == 204:
                    return {}
                # Handle empty response body
                if not response.content:
                    logger.error(
                        "lexicon_empty_response",
                        url=url,
                        status_code=response.status_code,
                        content_type=response.headers.get("content-type"),
                    )
                    raise LexiconAnswerError(
                        "Empty response from server",
                        status_code=response.status_code,
                        details={"url": url},
                    )
                try:
                    data = response.json()
                except ValueError as json_err:
                    logger.exception(
                        "lexicon_invalid_json",
                        url=url,
                        status_code=response.status_code,
                        content_length=len(response.content),
                        content_type=response.headers.get("content-type"),
                    )
                    # Nothing of the body: the answer to a sign-in holds the token,
                    # and these details are logged.
                    msg = f"Invalid JSON response: {json_err}"
                    raise LexiconAnswerError(
                        msg,
                        status_code=response.status_code,
                        details={
                            "url": url,
                            "content_type": response.headers.get("content-type"),
                        },
                    ) from json_err
                if not isinstance(data, dict):
                    raise LexiconAnswerError
                return data

            except httpx.RequestError as e:
                last_error = e
                # ConnectError means "the service isn't there" — retrying
                # with backoff just lengthens the UI hang. Break out
                # immediately and let the post-loop block convert this
                # to ExternalServiceError → HTTP 503.
                if isinstance(e, httpx.ConnectError):
                    logger.warning(
                        "lexicon_unreachable",
                        url=url,
                        error=str(e),
                    )
                    break
                if attempt < attempts - 1:
                    delay = self.retry_backoff[min(attempt, len(self.retry_backoff) - 1)]
                    logger.warning(
                        "lexicon_request_retry",
                        attempt=attempt + 1,
                        delay=delay,
                        error=str(e),
                    )
                    await asyncio.sleep(delay)
                continue

        # All retries exhausted. Wrap transport-layer failures (most
        # commonly httpx.ConnectError when Lexicon isn't deployed) into
        # ExternalServiceError so the cortex global handler maps it to
        # HTTP 503 + a typed envelope. Leaving last_error as a raw
        # httpx exception fell through to the 500 path with a full
        # stack trace in operator logs.
        if last_error:
            raise _unreachable(last_error) from last_error
        msg = "Request failed with unknown error"
        raise ExternalServiceError(service_name="Lexicon", reason=msg)

    async def get(
        self,
        endpoint: str,
        *,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Make GET request.

        Args:
            endpoint: API endpoint.
            params: Query parameters.

        Returns:
            JSON response.
        """
        return await self._request("GET", endpoint, params=params)

    async def post(
        self,
        endpoint: str,
        *,
        data: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Make POST request.

        Args:
            endpoint: API endpoint.
            data: JSON request body.
            params: Query parameters.

        Returns:
            JSON response.
        """
        return await self._request("POST", endpoint, json_data=data, params=params)

    # Authentication methods

    async def login(self, username: str, password: str) -> AuthConfig:
        """Authenticate with lexicon and return auth config.

        The caller is responsible for persisting the returned AuthConfig.

        Args:
            username: Lexicon username.
            password: Lexicon password.

        Returns:
            AuthConfig with tokens.

        Raises:
            LexiconClientError: On authentication failure.
        """
        response = await self.post(
            "/auth/login",
            data={"username": username, "password": password},
        )

        self.auth = AuthConfig.from_answer(response, username=username)

        logger.debug("lexicon_login_success", username=username)
        return self.auth

    def logout(self) -> None:
        """Clear authentication."""
        self.auth = AuthConfig()

    # Device Authorization Flow (RFC 8628)

    async def request_device_code(
        self,
        client_id: str = "chaoscypher-cli",
        scope: str = "read write",
    ) -> DeviceCodeResponse:
        """Request device and user codes for device authorization flow.

        This initiates OAuth 2.0 Device Authorization Grant (RFC 8628).
        The returned codes are used to complete authentication:
        1. Display verification_uri and user_code to user
        2. User opens URL in browser and enters code
        3. Poll with poll_device_token() until user completes auth

        Args:
            client_id: OAuth client identifier.
            scope: Requested OAuth scopes.

        Returns:
            DeviceCodeResponse with codes and URLs.

        Raises:
            LexiconClientError: On request failure.

        Example:
            device = await client.request_device_code()
            print(f"Visit {device.verification_uri}")
            print(f"Enter code: {device.user_code}")
        """
        response = await self.post(
            "/auth/device/code",
            data={"client_id": client_id, "scope": scope},
        )

        device = DeviceCodeResponse.from_dict(response)
        logger.info("device_code_requested", verification_uri=device.verification_uri)
        return device

    async def poll_device_token(
        self,
        device_code: str,
        client_id: str = "chaoscypher-cli",
        *,
        timeout: float | None = None,
        interval: float = 5.0,
        on_pending: Any | None = None,
    ) -> AuthConfig:
        """Poll for device token after user completes browser authentication.

        Continuously polls the token endpoint until:
        - User completes authentication (returns AuthConfig)
        - Device code expires (raises LexiconClientError)
        - Timeout is reached (raises LexiconClientError)

        Args:
            device_code: Device code from request_device_code().
            client_id: OAuth client identifier.
            timeout: Maximum seconds to poll (None = 900-second default).
            interval: Seconds between poll attempts.
            on_pending: Optional callback called on each pending poll.

        Returns:
            AuthConfig with access and refresh tokens.

        Raises:
            LexiconClientError: On expired code, denied access, or timeout.

        Example:
            device = await client.request_device_code()
            # ... user completes auth in browser ...
            auth = await client.poll_device_token(device.device_code)
        """
        import time

        start_time = time.time()
        max_time = timeout or 900  # 15 minutes default

        while True:
            elapsed = time.time() - start_time
            if elapsed > max_time:
                raise LexiconClientError(
                    status_code=408,
                    message="Device authorization timed out",
                    details={"elapsed": elapsed, "timeout": max_time},
                )

            try:
                response = await self.post(
                    "/auth/device/token",
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                        "device_code": device_code,
                        "client_id": client_id,
                    },
                )

                # Success! User completed authentication
                self.auth = AuthConfig.from_answer(response)

                logger.info(
                    "device_auth_success",
                    username=self.auth.username,
                )

                return self.auth

            except LexiconClientError as e:
                error_code = e.details.get("error", "")

                if error_code == "authorization_pending":
                    # User hasn't completed auth yet - keep polling
                    if on_pending:
                        on_pending()
                    await asyncio.sleep(interval)
                    continue

                if error_code == "slow_down":
                    # Server wants us to slow down
                    interval = min(interval + 5, 30)
                    await asyncio.sleep(interval)
                    continue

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

    # Package operations

    async def search(
        self,
        query: str = "",
        *,
        page: int = 1,
        limit: int = 20,
        sort_by: str = "relevance",
        is_public: bool | None = None,
        owner_id: str | None = None,
        conformance_class: str | None = None,
    ) -> tuple[list[PackageInfo], int]:
        """Search for packages on lexicon.

        Args:
            query: Search query string (empty returns all).
            page: Page number (1-indexed).
            limit: Results per page (max 100).
            sort_by: Sort order (relevance, stars, downloads, newest, updated, name).
            is_public: Filter by visibility.
            owner_id: Filter by owner ID.
            conformance_class: Filter by CCX conformance class (CCX 3.0).

        Returns:
            Tuple of (list of matching packages, total count).
        """
        params: dict[str, Any] = {
            "q": query,
            "type": "repositories",
            "page": page,
            "limit": limit,
            "sort": sort_by,
        }
        if is_public is not None:
            params["isPublic"] = str(is_public).lower()
        if owner_id:
            params["ownerId"] = owner_id
        if conformance_class:
            params["conformanceClass"] = conformance_class

        response = await self.get("/search", params=params)
        with readable_answer():
            data = response.get("data", {})
            hits = data.get("hits", [])
            return [PackageInfo.from_dict(p) for p in hits], int(data.get("total", len(hits)))

    async def get_package_info(
        self,
        owner_username: str,
        repo_name: str,
        version: str | None = None,
    ) -> PackageInfo:
        """Get package metadata.

        Note: This searches for the package by name since there's no direct
        info endpoint. For download, use download() directly.

        Args:
            owner_username: Package owner's username. May be ``""`` for a
                bare package reference; the match then falls back to
                name-only and must be unambiguous.
            repo_name: Repository/package name.
            version: Optional version (not used for search).

        Returns:
            Package metadata.
        """
        # Search for this specific package
        packages, _ = await self.search(
            query=repo_name,
            limit=100,
        )

        # Find exact match (name-only when no owner was specified)
        matches = [
            pkg
            for pkg in packages
            if pkg.name == repo_name
            and (not owner_username or pkg.owner_username == owner_username)
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise LexiconClientError(
                status_code=409,
                message="Ambiguous package name; use owner/name",
                details={
                    "name": repo_name,
                    "owners": sorted(pkg.owner_username for pkg in matches),
                },
            )

        raise LexiconClientError(
            status_code=404,
            message="Package not found",
            details={"owner": owner_username, "name": repo_name},
        )

    async def download(
        self,
        owner_username: str,
        repo_name: str,
        version: str = "latest",
    ) -> bytes:
        """Download package archive from lexicon.

        Args:
            owner_username: Package owner's username.
            repo_name: Repository/package name.
            version: Version tag (e.g., v1.0.0, 1.0.0, or latest).

        Returns:
            Archive bytes (.ccx content).

        Raises:
            LexiconClientError: On download failure.
        """
        # Each component is a single URL path segment; encode so a hostile
        # value ("../..", "a/b", "?x") cannot rewrite the request path.
        download_url = (
            f"{self.base_url}/packages/"
            f"{quote(owner_username, safe='')}/{quote(repo_name, safe='')}/{quote(version, safe='')}"
        )

        headers, kept_back = await self._bearer()

        # follow_redirects=False intentionally: the server can otherwise
        # 302-redirect package downloads to an arbitrary URL (cloud-metadata,
        # localhost services, etc.) and the response body would land on disk
        # as a "package" to process. If a future Lexicon server needs
        # cross-host redirects we should add manual per-hop URL validation.
        client = self._get_download_client()
        try:
            response = await client.get(download_url, headers=headers)
        except httpx.RequestError as exc:
            raise _unreachable(exc) from exc

        if response.status_code == 401:
            raise kept_back or LexiconSignInError(had_token=self.auth.is_authenticated)

        if response.status_code == 404:
            raise LexiconClientError(
                status_code=404,
                message="Package or version not found",
                details={
                    "owner": owner_username,
                    "name": repo_name,
                    "version": version,
                },
            )

        if response.status_code == 429:
            raise LexiconClientError(
                status_code=429,
                message="Rate limit exceeded",
                details={},
            )

        if response.status_code >= 400:
            raise _hub_error(response, "Download failed")
        _refuse_redirect(response)
        return response.content

    async def upload(
        self,
        archive_data: bytes,
        *,
        public: bool = True,
        message: str | None = None,
    ) -> UploadResult:
        """Upload a CCX 3.0 package archive to the Lexicon hub.

        Under the CCX 3.0 upload contract the hub accepts the multipart
        ``package`` field (Content-Type ``application/zip`` or
        ``application/vnd.ccx+zip``) and processes the package
        asynchronously, returning ``202`` with the standard data envelope
        ``{"data": {jobId, status, message}}`` rather than the final
        ``PackageInfo``. Callers poll the hub job endpoint for completion and
        then fetch package metadata via :meth:`get_package_info`.

        Args:
            archive_data: Archive bytes (.ccx content).
            public: Make package publicly visible.
            message: Optional upload/commit message.

        Returns:
            The queued upload job envelope (``job_id`` / ``status`` /
            ``message``).

        Raises:
            LexiconClientError: On upload failure or validation error.
        """
        if not self.auth.is_authenticated:
            raise LexiconSignInError(had_token=False)

        bearer, kept_back = await self._bearer()
        if kept_back:
            raise kept_back
        headers = {**self._get_headers(), **bearer}
        del headers["Content-Type"]  # Let httpx set multipart boundary

        upload_client = self._get_upload_client()
        # Content-Type application/zip is accepted by the CCX 3.0 hub
        # (application/vnd.ccx+zip is also accepted). Field name "package"
        # and filename "package.ccx" are pinned by the upload contract.
        files = {"package": ("package.ccx", archive_data, "application/zip")}
        data: dict[str, str] = {"public": str(public).lower()}
        if message:
            data["message"] = message

        # NOTE(lexicon-ccx-3.0): the pinned hub contract is the repo-scoped
        # endpoint POST /repositories/{repoId}/package. This client does not
        # currently carry a repoId (push is by archive only), so we keep the
        # existing flat /packages path until the hub exposes a repo-resolution
        # step. Field name, MIME, filename and the async job-envelope response
        # are already aligned to CCX 3.0. Tracked in internal/TODO.md
        # (§ CCX 3.0 migration P2, Lexicon hub upload-contract pairing).
        try:
            response = await upload_client.post(
                f"{self.base_url}/packages",
                files=files,
                data=data,
                headers=headers,
            )
        except httpx.RequestError as exc:
            raise _unreachable(exc) from exc

        if response.status_code == 401:
            raise LexiconSignInError(had_token=True)
        if response.status_code >= 400:
            raise _hub_error(response, "Upload failed")
        _refuse_redirect(response)

        # CCX 3.0: the hub returns 202 with the standard envelope
        # ``{"data": {jobId, status, message}}`` — unwrap ``data``. Fall back
        # to the top level so an older/bare ``{jobId, ...}`` body still parses.
        with readable_answer(
            "The hub took the upload, but its answer cannot be read. "
            "Look for the package on the hub before you upload it again."
        ):
            body = response.json()
            envelope = body.get("data", body)
            if not _text(envelope["jobId"]):
                raise ValueError
            return UploadResult(
                job_id=envelope["jobId"],
                status=_text(envelope.get("status")) or "",
                message=_text(envelope.get("message")) or "",
            )


__all__ = [
    "AuthConfig",
    "DeviceCodeResponse",
    "LexiconAnswerError",
    "LexiconClient",
    "LexiconClientError",
    "LexiconPlainHttpError",
    "LexiconSignInError",
    "PackageInfo",
    "UploadResult",
    "readable_answer",
    "refuse_plain_http",
]
