# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Backup API endpoints.

POST   /api/v1/backup              - Create a backup of the current database
GET    /api/v1/backup              - List available backups
POST   /api/v1/backup/{filename}/restore  - Restore from a backup
GET    /api/v1/backup/{filename}/download - Download a backup file
DELETE /api/v1/backup/{filename}   - Delete a specific backup
"""

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, status
from fastapi.responses import FileResponse

from chaoscypher_core.app_config import Settings, get_current_database_name
from chaoscypher_core.app_config import get_settings as get_settings_dep
from chaoscypher_core.exceptions import ConflictError
from chaoscypher_core.services.backup import BackupService
from chaoscypher_cortex.features.backup.models import (
    BackupListResponse,
    BackupResponse,
    RestoreResponse,
)
from chaoscypher_cortex.features.backup.service import BackupFeatureService
from chaoscypher_cortex.shared.api.responses import (
    AUTH_ERROR_RESPONSES,
    COMMON_ERROR_RESPONSES,
    NOT_FOUND_RESPONSE,
)
from chaoscypher_cortex.shared.auth.dependencies import CurrentUsername


router = APIRouter()

# Backup filenames follow the pattern: app_YYYYMMDD_HHMMSS.db
BackupFilename = Annotated[str, Path(pattern=r"^app_\d{8}_\d{6}\.db$")]


def get_backup_database(
    current: Annotated[str, Depends(get_current_database_name)],
    database: Annotated[
        str | None,
        Query(
            description="The database the backup belongs to, as listed. Refused with 409 "
            "when another one is active by now."
        ),
    ] = None,
) -> str:
    """The active database, once it is the one the caller means.

    Scheduled backups of several databases can carry the same filename, so a
    filename alone does not say which database a request is about: a switch
    in another tab, or by the CLI, would aim it at the wrong one.
    """
    if database is not None and database != current:
        msg = (
            f"This backup belongs to the database '{database}', but the active database is "
            f"now '{current}'. Nothing was changed; switch to '{database}' first."
        )
        raise ConflictError(msg)
    return current


def get_named_database(
    current: Annotated[str, Depends(get_current_database_name)],
    database: Annotated[
        str,
        Query(description="The database the backup belongs to. It must be the active one."),
    ],
) -> str:
    """:func:`get_backup_database` where the caller must name the database.

    For what cannot be undone: every scheduled backup of one run has the same
    filename in each database's folder, so without the name a delete or a
    restore would silently take whichever database is active.
    """
    return get_backup_database(current, database)


def get_backup_service(
    settings: Annotated[Settings, Depends(get_settings_dep)],
) -> BackupFeatureService:
    """Create BackupFeatureService with DI."""
    core_service = BackupService(
        data_dir=str(settings.data_dir),
        backup_subdir=settings.backup.backup_dir,
    )
    return BackupFeatureService(core_service)


@router.post(
    "",
    response_model=BackupResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def create_backup(
    _: CurrentUsername,
    database_name: Annotated[str, Depends(get_current_database_name)],
    service: Annotated[BackupFeatureService, Depends(get_backup_service)],
) -> dict[str, Any]:
    """Create a backup of the current database.

    Returns 201 Created since a new backup file is created.

    The VACUUM INTO copy is blocking disk I/O — run it off the event loop
    (same pattern as the backup scheduler in lifespan.py).
    """
    return await asyncio.to_thread(service.create_backup, database_name)


@router.get(
    "",
    response_model=BackupListResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def list_backups(
    _: CurrentUsername,
    database_name: Annotated[str, Depends(get_current_database_name)],
    service: Annotated[BackupFeatureService, Depends(get_backup_service)],
) -> dict[str, Any]:
    """List available backups for the current database."""
    backups = service.list_backups(database_name)
    return {"backups": backups}


@router.post(
    "/{filename}/restore",
    response_model=RestoreResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def restore_backup(
    _: CurrentUsername,
    filename: BackupFilename,
    database_name: Annotated[str, Depends(get_named_database)],
    service: Annotated[BackupFeatureService, Depends(get_backup_service)],
) -> dict[str, str | None]:
    """Replace the database named by ``database`` with a backup of it.

    A copy of the previous state stays beside the database (``safety_copy``).

    The safety copy + restore copy are blocking disk I/O — run them off
    the event loop. Core BackupService raises ChaosCypherException
    subclasses (NotFoundError/ValidationError/OperationError); the global
    domain handler maps them to 404/400/422.
    """
    return await asyncio.to_thread(service.restore_backup, database_name, filename)


@router.get(
    "/{filename}/download",
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def download_backup(
    _: CurrentUsername,
    filename: BackupFilename,
    database_name: Annotated[str, Depends(get_backup_database)],
    service: Annotated[BackupFeatureService, Depends(get_backup_service)],
) -> FileResponse:
    """Download a backup file.

    A missing backup raises core NotFoundError → 404 via the global
    domain handler.
    """
    path = service.get_backup_path(database_name, filename)
    return FileResponse(
        path=str(path),
        filename=filename,
        media_type="application/x-sqlite3",
    )


@router.delete(
    "/{filename}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def delete_backup(
    _: CurrentUsername,
    filename: BackupFilename,
    database_name: Annotated[str, Depends(get_named_database)],
    service: Annotated[BackupFeatureService, Depends(get_backup_service)],
) -> None:
    """Delete a backup of the database named by ``database``.

    Off the event loop: it waits for a restore of that database to finish.
    A missing backup raises core NotFoundError → 404 via the global
    domain handler.
    """
    await asyncio.to_thread(service.delete_backup, database_name, filename)
