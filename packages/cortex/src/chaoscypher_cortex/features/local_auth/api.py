# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only
"""Local auth HTTP routes.

Public routes: /status, /setup, /login, /logout
Internal: /verify (nginx auth_request target)
Authenticated: /me, /password, /username, /keys

Auth is satisfied by either a session cookie (set on login/setup) OR an
``Authorization: Bearer <api_key>`` header. Nginx's auth_request subrequest
calls /verify; the endpoint returns 200 with X-Auth-User on success, 401 on
failure.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from chaoscypher_core.services.local_auth import (
    ApiKeyNotFound,
    CredentialsAlreadyInitialized,
    CredentialsNotInitialized,
    InvalidPassword,
    InvalidSessionCookie,
    UsernameMismatch,
)
from chaoscypher_cortex.features.local_auth.bearer_throttle import (
    BEARER_BLOCK_SECONDS,
    BEARER_FAILURE_LIMIT,
    FailureThrottle,
)
from chaoscypher_cortex.features.local_auth.models import (
    ApiKeyCreateRequest,
    ApiKeyCreateResponse,
    ApiKeyListItem,
    AuthStatusResponse,
    ChangePasswordRequest,
    ChangeUsernameRequest,
    LoginRequest,
    SetupRequest,
    UserResponse,
)
from chaoscypher_cortex.shared.api.responses import (
    AUTH_ERROR_RESPONSES,
    COMMON_ERROR_RESPONSES,
    CONFLICT_RESPONSE,
    NOT_FOUND_RESPONSE,
)
from chaoscypher_cortex.shared.auth.dependencies import encode_auth_user
from chaoscypher_cortex.shared.utils.client_ip import client_ip


if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.types import Scope

    from chaoscypher_cortex.features.local_auth.service import LocalAuthService
    from chaoscypher_cortex.features.local_auth.setup_gate import SetupGate


logger = structlog.get_logger(__name__)

_bearer = HTTPBearer(auto_error=False)


def build_router(  # noqa: C901, PLR0915
    service: LocalAuthService,
    *,
    cookie_name: str,
    cookie_secure_provider: Callable[[], bool],
    setup_gate: SetupGate,
) -> APIRouter:
    """Return the configured APIRouter for the local-auth feature.

    This is a factory function — not a FastAPI dependency — because the
    service + cookie settings are resolved in ``main.py``'s lifespan and
    passed once at mount time.

    Args:
        service: The ``LocalAuthService`` orchestrator to wire into routes.
        cookie_name: Name of the session cookie to set/read.
        cookie_secure_provider: Callable returning whether to mark the cookie
            ``Secure`` (HTTPS-only). Called on every cookie write so that
            enabling TLS at runtime takes effect without an app rebuild
            (mirrors the ``settings_provider`` pattern used by
            ``NetworkAccessMiddleware``).
        setup_gate: Decides who may create the account and saves the answer
            about network access that comes with it.

    Returns:
        An ``APIRouter`` mounted at ``/api/v1/auth`` with all auth routes.
    """
    router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

    # Per-router (so per-app) so tests and multi-mount setups stay isolated.
    bearer_throttle = FailureThrottle()
    # The gate lets one setup through at a time; waiting here keeps the threads free.
    setup_lock = asyncio.Lock()

    def _set_cookie(response: Response, value: str) -> None:
        """Set the signed session cookie on the outgoing response."""
        response.set_cookie(
            key=cookie_name,
            value=value,
            httponly=True,
            secure=cookie_secure_provider(),
            samesite="strict",
            path="/",
        )

    def _clear_cookie(response: Response) -> None:
        """Clear the session cookie. Mirrors setter attrs so browsers honor the deletion."""
        response.delete_cookie(
            key=cookie_name,
            path="/",
            httponly=True,
            secure=cookie_secure_provider(),
            samesite="strict",
        )

    def _verify_bearer_blocking(client: str, credentials: str) -> str | None:
        """Verify a bearer token in a worker thread, throttle-checked in place.

        Both the block check and the failure count happen here, inside the
        thread, and that placement is the whole point. The guard used to be
        evaluated on arrival and the failure recorded back on the event loop
        after the thread returned, which left the two ends of the window wide
        open: every request that arrived before the fifth failure *completed*
        had already passed the guard, so 30 concurrent attempts from one
        address bought 30 full bcrypt scans and the throttle capped nothing.

        Re-reading the block here means a request that queued on the shared
        thread limiter sees blocks latched by attempts that started ahead of
        it, and recording the failure here latches it as early as it can be
        known. Attempts are deliberately not counted on *entry*: a client
        verifying several valid keys in parallel is legitimate and must not
        throttle itself.

        Returns:
            The matching key id, or ``None`` when the key does not verify or
            the client is blocked — the caller only needs "not authenticated".

        """
        if bearer_throttle.is_blocked(client):
            return None
        key_id = service.verify_api_key(credentials)
        if key_id is None:
            if bearer_throttle.record_failure(client):
                logger.warning(
                    "bearer_auth_blocked",
                    client_ip=client,
                    failures=BEARER_FAILURE_LIMIT,
                    block_seconds=BEARER_BLOCK_SECONDS,
                )
        else:
            bearer_throttle.record_success(client)
        return key_id

    async def _resolve_username(
        request: Request,
        bearer: HTTPAuthorizationCredentials | None,
    ) -> str | None:
        """Resolve auth from cookie OR bearer token.

        Cookie wins when both are present. Returns ``None`` if the caller is
        not authenticated by either mechanism. The credential lookups touch
        bcrypt + file I/O, so they run in a thread to keep the event loop
        responsive.

        nginx runs this resolution as an ``auth_request`` subrequest on every
        ``/api/`` call, so the bearer arm is unauthenticated attack surface.
        It is guarded by ``bearer_throttle``: repeated failures from one
        client stop reaching the key lookup at all. The cookie arm above is
        deliberately outside that guard — it must never be collateral.
        """
        cookie = request.cookies.get(cookie_name)
        if cookie:
            try:
                return await asyncio.to_thread(service.verify_session_cookie, cookie)
            except InvalidSessionCookie:
                pass
        if bearer and bearer.scheme.lower() == "bearer":
            client = client_ip(request)
            # Cheap pre-check so a blocked client never occupies a thread at
            # all; the authoritative one runs inside the thread, where it can
            # see blocks latched by attempts already in flight.
            if bearer_throttle.is_blocked(client):
                return None
            matched = await asyncio.to_thread(_verify_bearer_blocking, client, bearer.credentials)
            if matched:
                return await asyncio.to_thread(service.get_username)
        return None

    async def _require_username(
        request: Request,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> str:
        """Return the authenticated username or raise 401."""
        username = await _resolve_username(request, bearer)
        if username is None:
            raise HTTPException(status_code=401, detail="not authenticated")
        return username

    @router.get(
        "/status",
        response_model=AuthStatusResponse,
        responses={
            **COMMON_ERROR_RESPONSES,
        },
    )
    async def get_status(request: Request) -> AuthStatusResponse:
        """Return setup/auth state for the current caller."""
        cookie = request.cookies.get(cookie_name)
        answer = await asyncio.to_thread(service.status, session_cookie=cookie)
        if answer.setup_needed and setup_gate.code_needed(request.scope):
            answer.setup_code_needed = True
            # Also after a forgotten password: the credentials went while the server ran.
            await asyncio.to_thread(setup_gate.show_code_once)
        return answer

    def _create_account(scope: Scope, req: SetupRequest) -> str:
        """Save the answer and make the account, with no other setup in between.

        Returns:
            The session cookie of the new account.
        """
        given = req.setup_code.get_secret_value() if req.setup_code else None
        with setup_gate.alone():
            if service.has_account():
                raise HTTPException(status_code=409, detail="already initialized")
            setup_gate.check_code(scope, given)
            setup_gate.check_answer(scope, req.network_access, accepted=req.accept_losing_access)
            # The answer first: an account must never exist without it.
            before = setup_gate.save_answer(scope, req.network_access)
            try:
                cookie = service.setup(req.username, req.password.get_secret_value())
            except Exception as exc:
                setup_gate.take_answer_back(before)
                if isinstance(exc, CredentialsAlreadyInitialized):
                    raise HTTPException(status_code=409, detail="already initialized") from exc
                raise
            setup_gate.forget_code()
        return cookie

    @router.post(
        "/setup",
        response_model=UserResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
            **CONFLICT_RESPONSE,
        },
    )
    async def setup(req: SetupRequest, request: Request, response: Response) -> UserResponse:
        """First-run admin bootstrap, with the answer who may reach the installation.

        403 without the setup code where one is needed, 429 after too many wrong ones; 409
        if already initialized, if an environment variable wins over the answer, or if the
        caller would lock itself out and has not said that this is meant.
        """
        async with setup_lock:
            cookie = await asyncio.to_thread(_create_account, request.scope, req)
        _set_cookie(response, cookie)
        return UserResponse(username=req.username)

    @router.post(
        "/login",
        response_model=UserResponse,
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
            **CONFLICT_RESPONSE,
        },
    )
    async def login(req: LoginRequest, response: Response) -> UserResponse:
        """Validate password and issue a session cookie."""
        try:
            cookie = await asyncio.to_thread(
                service.login, req.username, req.password.get_secret_value()
            )
        except (InvalidPassword, UsernameMismatch) as exc:
            raise HTTPException(status_code=401, detail="invalid credentials") from exc
        except CredentialsNotInitialized as exc:
            raise HTTPException(status_code=409, detail="setup required") from exc
        _set_cookie(response, cookie)
        return UserResponse(username=req.username)

    @router.post(
        "/logout",
        status_code=status.HTTP_204_NO_CONTENT,
        responses={
            **COMMON_ERROR_RESPONSES,
        },
    )
    async def logout(
        request: Request,
        response: Response,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> None:
        """Clear the caller's session cookie; a signed-in caller also ends every session.

        The route is public, so that a browser with an old cookie can drop it.
        Ending the sessions is not: anyone on the network could otherwise keep
        the person signed out.
        """
        if await _resolve_username(request, bearer) is not None:
            await asyncio.to_thread(service.logout)
        _clear_cookie(response)

    @router.get(
        "/verify",
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
        },
    )
    async def verify(
        request: Request,
        response: Response,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> Response:
        """Nginx ``auth_request`` target — 200 + X-Auth-User or 401."""
        username = await _resolve_username(request, bearer)
        if username is None:
            raise HTTPException(status_code=401, detail="not authenticated")
        response.headers["X-Auth-User"] = encode_auth_user(username)
        response.status_code = 200
        return response

    @router.get(
        "/me",
        response_model=UserResponse,
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
        },
    )
    async def me(
        request: Request,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> UserResponse:
        """Return the authenticated caller's username."""
        return UserResponse(username=await _require_username(request, bearer))

    @router.post(
        "/password",
        status_code=status.HTTP_204_NO_CONTENT,
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
        },
    )
    async def change_password(
        req: ChangePasswordRequest,
        response: Response,
        request: Request,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> None:
        """Rotate the admin password. Clears cookie, forcing re-login."""
        username = await _require_username(request, bearer)
        try:
            await asyncio.to_thread(
                service.change_password,
                username,
                req.old_password.get_secret_value(),
                req.new_password.get_secret_value(),
            )
        except InvalidPassword as exc:
            raise HTTPException(status_code=403, detail="invalid password") from exc
        _clear_cookie(response)

    @router.post(
        "/username",
        response_model=UserResponse,
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
        },
    )
    async def change_username(
        req: ChangeUsernameRequest,
        response: Response,
        request: Request,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> UserResponse:
        """Rename the admin account and issue a fresh cookie for the new name."""
        old_username = await _require_username(request, bearer)
        try:
            new_cookie = await asyncio.to_thread(
                service.change_username,
                old_username,
                req.password.get_secret_value(),
                req.new_username,
            )
        except InvalidPassword as exc:
            raise HTTPException(status_code=403, detail="invalid password") from exc
        _set_cookie(response, new_cookie)
        return UserResponse(username=req.new_username)

    @router.post(
        "/keys",
        response_model=ApiKeyCreateResponse,
        status_code=status.HTTP_201_CREATED,
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
        },
    )
    async def create_key(
        req: ApiKeyCreateRequest,
        request: Request,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> ApiKeyCreateResponse:
        """Mint a new API key. Plaintext returned once — caller must store it."""
        await _require_username(request, bearer)
        return await asyncio.to_thread(service.create_api_key, req.name)

    @router.get(
        "/keys",
        response_model=list[ApiKeyListItem],
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
        },
    )
    async def list_keys(
        request: Request,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> list[ApiKeyListItem]:
        """List API keys (no hashes, no plaintext material)."""
        await _require_username(request, bearer)
        return await asyncio.to_thread(service.list_api_keys)

    @router.delete(
        "/keys/{key_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        responses={
            **COMMON_ERROR_RESPONSES,
            **AUTH_ERROR_RESPONSES,
            **NOT_FOUND_RESPONSE,
        },
    )
    async def revoke_key(
        key_id: str,
        request: Request,
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> None:
        """Revoke the API key with the given id. 404 if not found."""
        await _require_username(request, bearer)
        try:
            await asyncio.to_thread(service.revoke_api_key, key_id)
        except ApiKeyNotFound as exc:
            raise HTTPException(status_code=404, detail="key not found") from exc

    return router
