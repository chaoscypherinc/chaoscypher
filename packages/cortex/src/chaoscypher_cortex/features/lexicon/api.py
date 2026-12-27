# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Lexicon API Endpoints - Thin layer over core LexiconService.

Provides REST API endpoints for lexicon operations. All business logic
and models are imported from chaoscypher_core.services.lexicon.

Endpoints:
    Auth:
        POST /auth/device   - Initiate device authorization flow
        POST /auth/poll     - Poll for device token
        POST /auth/login    - Username/password login
        POST /auth/token    - Direct token authentication
        POST /auth/logout   - Clear credentials
        GET  /auth/status   - Get current auth status

    Packages:
        GET  /search              - Search packages
        GET  /r/{owner}/{name}    - Get package info
        POST /upload              - Upload package
"""

import asyncio
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field

from chaoscypher_core.app_config import Settings, get_settings
from chaoscypher_core.services.lexicon import (
    LexiconAnswerError,
    LexiconAuthResponse,
    LexiconAuthStatus,
    LexiconClientError,
    LexiconDeviceCodeRequest,
    LexiconDeviceCodeResponse,
    LexiconLoginRequest,
    LexiconPackageInfo,
    LexiconPlainHttpError,
    LexiconPollRequest,
    LexiconSearchRequest,
    LexiconSearchResponse,
    LexiconService,
    LexiconSignInError,
    LexiconTokenRequest,
    LexiconUploadRequest,
    LexiconUploadResponse,
    SettingsLexiconStorage,
    stored_lexicon_settings,
)
from chaoscypher_core.settings import same_hub
from chaoscypher_cortex.shared.api.dependencies import (
    LimitParam,
)
from chaoscypher_cortex.shared.api.errors import read_capped_upload
from chaoscypher_cortex.shared.api.responses import (
    AUTH_ERROR_RESPONSES,
    COMMON_ERROR_RESPONSES,
    CONFLICT_RESPONSE,
    NOT_FOUND_RESPONSE,
    RATE_LIMIT_RESPONSE,
    SERVICE_UNAVAILABLE_RESPONSE,
    ErrorDetail,
)
from chaoscypher_cortex.shared.auth.dependencies import CurrentUsername


logger = structlog.get_logger(__name__)

router = APIRouter()


# =============================================================================
# Factory Function
# =============================================================================


async def _refuse_another_hub(lexicon_url: str | None) -> None:
    """Refuse a request that names another hub than the one in the settings.

    A sign-in makes its hub the one everybody here uses, and this server calls the
    address: neither is for a request to choose. The hub in the settings is the
    operator's own choice, also on a private network.

    Args:
        lexicon_url: The request's ``lexicon_url`` value, if it has one.

    Raises:
        HTTPException: 400 when it leads to another hub.

    """
    if lexicon_url is None:
        return
    configured = await asyncio.to_thread(stored_lexicon_settings)
    if not same_hub(lexicon_url, configured.url):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ErrorDetail(
                code="VALIDATION_FAILED",
                message=(
                    "lexicon_url is not the hub in the settings. Leave it out, or change "
                    "the hub in the Settings (lexicon.url) first."
                ),
            ).model_dump(),
        )


def get_lexicon_service() -> LexiconService:
    """The hub service, with the sign-in kept in settings.yaml.

    Returns:
        Configured LexiconService instance.
    """
    return LexiconService(SettingsLexiconStorage())


def _handle_lexicon_error(e: LexiconClientError) -> HTTPException:
    """Convert LexiconClientError to HTTPException with a sanitized body.

    The upstream ``e.message`` and ``e.details`` may contain internal
    URLs, field names, or other server-side info. Log them at WARNING
    and return a sanitized envelope to the client.

    Args:
        e: Lexicon client error.

    Returns:
        HTTPException with appropriate status code and sanitized detail.
    """
    if isinstance(e, LexiconSignInError):
        # Not 401: that says the session in *this* app is over, and the page
        # would send the person to its own login.
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=ErrorDetail(code="LEXICON_SIGN_IN_NEEDED", message=e.message).model_dump(),
        )
    if isinstance(e, LexiconPlainHttpError):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ErrorDetail(code="LEXICON_PLAIN_HTTP", message=e.message).model_dump(),
        )
    status_map = {
        401: 401,  # Unauthorized
        403: 403,  # Forbidden
        404: 404,  # Not Found
        408: 408,  # Request Timeout (device code expired)
        410: 408,  # Gone -> Request Timeout
        429: 429,  # Too Many Requests — an upstream rate limit is not an
        # outage; collapsing it to 503 flips the UI into its
        # "registry not deployed" state.
    }
    own_words = isinstance(e, LexiconAnswerError)
    # Default to Service Unavailable
    http_status = 503 if own_words else status_map.get(e.status_code, 503)
    logger.warning(
        "lexicon_upstream_error",
        status_code=e.status_code,
        upstream_message=e.message,
        upstream_details=e.details,
    )
    return HTTPException(
        status_code=http_status,
        detail=ErrorDetail(
            code="LEXICON_UPSTREAM_ERROR",
            message=e.message if own_words else "Upstream lexicon request failed",
        ).model_dump(),
    )


# =============================================================================
# Auth Endpoints
# =============================================================================


@router.post(
    "/auth/device",
    response_model=LexiconDeviceCodeResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
        **RATE_LIMIT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def request_device_code(
    _: CurrentUsername,
    request: LexiconDeviceCodeRequest,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
) -> LexiconDeviceCodeResponse:
    """Initiate device authorization flow.

    Starts OAuth 2.0 Device Authorization Grant. Returns codes for
    user to complete authentication in a browser.

    Args:
        request: Device code request parameters.
        service: Lexicon service instance.

    Returns:
        Device code response with verification URL and codes.
    """
    await _refuse_another_hub(request.lexicon_url)
    try:
        return await service.request_device_code(request)
    except LexiconClientError as e:
        logger.exception(
            "device_code_request_failed",
            lexicon_url=request.lexicon_url,
        )
        raise _handle_lexicon_error(e) from e


@router.post(
    "/auth/poll",
    response_model=LexiconAuthResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
        **RATE_LIMIT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def poll_device_token(
    _: CurrentUsername,
    request: LexiconPollRequest,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
) -> LexiconAuthResponse:
    """Poll for device token.

    Single poll to check if user has completed browser authentication.
    Returns immediately with success or pending status.

    Args:
        request: Poll request with device code.
        service: Lexicon service instance.

    Returns:
        Auth response with success status.
    """
    await _refuse_another_hub(request.lexicon_url)
    try:
        return await service.poll_device_token(request)
    except LexiconClientError as e:
        logger.exception(
            "device_token_poll_failed",
            lexicon_url=request.lexicon_url,
        )
        raise _handle_lexicon_error(e) from e


@router.post(
    "/auth/login",
    response_model=LexiconAuthResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
        **RATE_LIMIT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def login(
    _: CurrentUsername,
    request: LexiconLoginRequest,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
) -> LexiconAuthResponse:
    """Login with username and password.

    Authenticates with lexicon using credentials.

    Args:
        request: Login request with credentials.
        service: Lexicon service instance.

    Returns:
        Auth response with success status.
    """
    await _refuse_another_hub(request.lexicon_url)
    try:
        return await service.login(request)
    except LexiconClientError as e:
        logger.exception(
            "lexicon_login_failed",
            lexicon_url=request.lexicon_url,
            username=request.username,
        )
        raise _handle_lexicon_error(e) from e


@router.post(
    "/auth/token",
    response_model=LexiconAuthResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def set_token(
    _: CurrentUsername,
    request: LexiconTokenRequest,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
) -> LexiconAuthResponse:
    """Set token directly.

    Used for CI/automation scenarios where token is provided directly.

    Args:
        request: Token request with JWT.
        service: Lexicon service instance.

    Returns:
        Auth response with success status.
    """
    await _refuse_another_hub(request.lexicon_url)
    try:
        return await asyncio.to_thread(service.set_token, request)
    except LexiconClientError as e:
        raise _handle_lexicon_error(e) from e


@router.post(
    "/auth/logout",
    response_model=LexiconAuthResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def logout(
    _: CurrentUsername,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
) -> LexiconAuthResponse:
    """Clear lexicon credentials.

    Returns:
        Auth response confirming logout.
    """
    return await asyncio.to_thread(service.logout)


@router.get(
    "/auth/status",
    response_model=LexiconAuthStatus,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def get_auth_status(
    _: CurrentUsername,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
) -> LexiconAuthStatus:
    """Get current lexicon authentication status.

    Returns:
        Current auth status including username and token presence.
    """
    return await asyncio.to_thread(service.get_auth_status)


# =============================================================================
# Package Endpoints
# =============================================================================


@router.get(
    "/search",
    response_model=LexiconSearchResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
        **RATE_LIMIT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def search_packages(
    _: CurrentUsername,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
    limit: LimitParam,
    query: str = Query("", description="Search query string (empty returns all)"),
    page: int = Query(1, ge=1, description="Page number"),
    sort_by: str = Query("downloads", description="Sort by field"),
    is_public: bool | None = Query(None, description="Filter by visibility"),
    owner_id: str | None = Query(None, description="Filter by owner ID"),
    conformance_class: str | None = Query(None, description="Filter by CCX conformance class"),
) -> LexiconSearchResponse:
    """Search for packages on lexicon.

    Args:
        query: Search query string (empty returns all packages).
        page: Page number (1-indexed).
        limit: Results per page.
        sort_by: Sort results (relevance, stars, downloads, newest, updated, name).
        is_public: Filter by visibility.
        owner_id: Filter by owner ID.
        conformance_class: Filter by CCX conformance class.
        service: Lexicon service instance.

    Returns:
        Search response with matching packages.
    """
    try:
        # LimitParam clamps to pagination.max_page_size (1000), but the hub
        # request model caps limit at 100 — without this clamp 101..1000
        # raised a pydantic ValidationError inside the handler (a 500).
        request = LexiconSearchRequest(
            query=query,
            page=page,
            limit=min(limit, 100),
            sort_by=sort_by,
            is_public=is_public,
            owner_id=owner_id,
            conformance_class=conformance_class,
        )
        return await service.search(request)
    except LexiconClientError as e:
        logger.exception("lexicon_search_failed", query_length=len(query))
        raise _handle_lexicon_error(e) from e


@router.get(
    "/r/{owner}/{name}",
    response_model=LexiconPackageInfo,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
        **RATE_LIMIT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def get_package_info(
    owner: str,
    name: str,
    _: CurrentUsername,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
) -> LexiconPackageInfo:
    """Get package metadata.

    Args:
        owner: Package owner's username.
        name: Repository/package name.
        service: Lexicon service instance.

    Returns:
        Package metadata.
    """
    try:
        return await service.get_package_info(owner, name)
    except LexiconClientError as e:
        logger.exception(
            "lexicon_get_package_failed",
            owner=owner,
            name=name,
        )
        raise _handle_lexicon_error(e) from e


class LexiconImportRequest(BaseModel):
    """Request body for queuing a Lexicon package import."""

    owner_username: str = Field(..., description="Lexicon package owner username.")
    repo_name: str = Field(..., description="Lexicon package repository name.")
    version: str = Field("latest", description="Package version tag (defaults to latest).")


class LexiconImportResponse(BaseModel):
    """Response for a queued Lexicon package import."""

    message: str
    task_id: str
    status: str
    owner_username: str
    repo_name: str
    version: str


@router.post(
    "/import",
    response_model=LexiconImportResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def import_package(
    _: CurrentUsername,
    request: LexiconImportRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> LexiconImportResponse:
    """Queue a Lexicon package import.

    Enqueues a background ``lexicon_import`` operation that downloads the
    package and imports it into the current database. Returns immediately
    with a ``task_id`` the client can poll via ``/queue/tasks/{task_id}``.
    """
    from chaoscypher_core.constants import QUEUE_OPERATIONS
    from chaoscypher_core.queue import queue_client

    package_key = f"{request.owner_username}/{request.repo_name}"

    task_id = await queue_client.enqueue_task(
        queue=QUEUE_OPERATIONS,
        operation="lexicon_import",
        data={
            "owner_username": request.owner_username,
            "repo_name": request.repo_name,
            "version": request.version,
            "database_name": settings.current_database,
        },
        priority=settings.priorities.background,
        metadata={
            "operation_type": "lexicon_import",
            "package": package_key,
            # The post-import reindex handler reads database_name from task
            # METADATA (falling back to "default"), and cancel-by-database
            # scoping matches on it — data= alone is not enough.
            "database_name": settings.current_database,
        },
    )

    return LexiconImportResponse(
        message=f"Import of {package_key} queued. Check Queue Monitor for status.",
        task_id=task_id,
        status="queued",
        owner_username=request.owner_username,
        repo_name=request.repo_name,
        version=request.version,
    )


@router.post(
    "/upload",
    response_model=LexiconUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
        **RATE_LIMIT_RESPONSE,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def upload_package(
    _: CurrentUsername,
    service: Annotated[LexiconService, Depends(get_lexicon_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: UploadFile = File(..., description="Package archive (.ccx)"),
    public: bool = Query(True, description="Make package publicly visible"),
    message: str | None = Query(None, description="Upload message"),
) -> LexiconUploadResponse:
    """Upload package archive to lexicon.

    Requires authentication. The archive must be a valid .ccx file.

    Under the CCX 3.0 hub contract the upload is processed asynchronously,
    so this returns the queued job envelope (job id + status), not the
    finished package metadata.

    Args:
        file: Package archive file.
        public: Whether package is publicly visible.
        message: Optional upload message.
        service: Lexicon service instance.
        settings: Application settings.

    Returns:
        The queued upload job envelope.
    """
    max_upload_bytes = settings.batching.max_upload_bytes
    try:
        content = await read_capped_upload(file, max_upload_bytes, "Package file")
        request = LexiconUploadRequest(public=public, message=message)
        return await service.upload(content, request)
    except LexiconClientError as e:
        logger.exception(
            "lexicon_upload_failed",
            filename=file.filename,
            public=public,
        )
        raise _handle_lexicon_error(e) from e
