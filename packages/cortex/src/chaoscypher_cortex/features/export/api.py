# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Export API Endpoints.

POST /api/v1/exports - Queue graph export
POST /api/v1/exports/by_sources - Queue source-filtered export
POST /api/v1/exports/import - Queue CCX import.
"""

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, Depends, File, Query, UploadFile, status

from chaoscypher_core.app_config import Settings, get_settings
from chaoscypher_core.constants import INCLUDE_WORKFLOWS_HELP
from chaoscypher_core.operations.export_operations_service import (
    ExportOperationsService,
)
from chaoscypher_core.utils.disk import check_disk_space
from chaoscypher_cortex.features.export.models import ExportResponse, ImportResponse
from chaoscypher_cortex.features.export.service import ExportService
from chaoscypher_cortex.shared.api.responses import (
    AUTH_ERROR_RESPONSES,
    COMMON_ERROR_RESPONSES,
    SERVICE_UNAVAILABLE_RESPONSE,
)
from chaoscypher_cortex.shared.auth.dependencies import CurrentUsername


router = APIRouter()


def get_export_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> ExportService:
    """Get ExportService instance (VSA pattern).

    Creates service with operations manager from shared infrastructure.
    """
    # ExportOperationsService only enqueues here; the worker builds its own
    # task-database-scoped repositories when the export actually runs.
    export_service = ExportOperationsService()

    return ExportService(export_service, settings)


@router.post(
    "",
    response_model=ExportResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def create_export(
    _: CurrentUsername,
    export_service: Annotated[ExportService, Depends(get_export_service)],
    include_templates: bool = Query(True, description="Include user templates in export"),
    include_knowledge: bool = Query(True, description="Include knowledge nodes and edges"),
    include_workflows: bool = Query(True, description=INCLUDE_WORKFLOWS_HELP),
    include_sources: bool = Query(True, description="Include document sources and metadata"),
    include_embeddings: bool = Query(
        False, description="Include embedding vectors (for same-model migration)"
    ),
) -> ExportResponse:
    """Queue a knowledge graph export as a .ccx file.

    **Creates a compressed package (CCX 3.0 format)** containing selected graph components.

    **Query Parameters:**
    - `include_templates`: Include user-created templates
    - `include_knowledge`: Include knowledge graph nodes and edges
    - `include_workflows`: Include workflow trigger rows only (the importer skips them)
    - `include_sources`: Include document sources and metadata
    - `include_embeddings`: Include embedding vectors (for same-model migration)

    **Returns:**
    - 202 Accepted: Task queued with task_id for status tracking

    **How to Download:**
    1. Note the returned `task_id`
    2. Poll `GET /api/v1/queue/tasks/{task_id}` for status
    3. When status is "complete", download via `GET /api/v1/queue/tasks/{task_id}/result`
       (`filename`, base64 `content`, `size_bytes`, and `warnings`: data that was
       requested but could not be included, e.g. unreadable workflow triggers)

    **Export Contents:**
    - Templates: User-created node/edge templates
    - Knowledge: All knowledge graph nodes and edges
    - Workflows: Workflow trigger rows only (no definitions or steps; the importer skips them)
    - Sources: Document sources with chunks and metadata
    """
    check_disk_space(Path(str(get_settings().data_dir)))
    return await export_service.queue_export(
        include_templates=include_templates,
        include_knowledge=include_knowledge,
        include_workflows=include_workflows,
        include_sources=include_sources,
        include_embeddings=include_embeddings,
    )


@router.post(
    "/import",
    response_model=ImportResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def create_import(
    _: CurrentUsername,
    export_service: Annotated[ExportService, Depends(get_export_service)],
    file: UploadFile = File(
        ..., description="CCX package file"
    ),  # FastAPI File() is safe as default
    merge: bool = Query(
        False,
        description=(
            "Template handling only: reuse a local template that shares a name "
            "(True) or always create fresh, self-contained templates (False). "
            "Import is ALWAYS additive — entities upsert by IRI; existing data "
            "is never cleared."
        ),
    ),
) -> ImportResponse:
    """Queue a knowledge graph package import.

    **Uploads and processes a .ccx file (CCX 3.0 format)** containing graph data.

    **Import is additive (upsert-by-IRI):**
    Imported templates, entities, edges, and sources are merged into the current
    database, matched by their stable CCX IRI — re-importing the same package
    updates rows rather than duplicating them, and existing data is never
    cleared. Import package after package to accumulate them.

    **Request:**
    - `file`: .ccx package file to import
    - `merge`: Template-handling policy only (import is additive regardless):
      - **True**: reuse a local template that shares a name with a package template
      - **False** (default): always create fresh, self-contained templates

    **Returns:**
    - 202 Accepted: Task queued with task_id for status tracking

    **How to Track:**
    1. Note the returned `task_id`
    2. Poll `GET /api/v1/queue/tasks/{task_id}` for status
    3. When complete, get results via `GET /api/v1/queue/tasks/{task_id}/result`

    **Import Results Include:**
    - Number of templates imported
    - Number of nodes imported
    - Number of edges imported
    - Number of workflows imported
    - Any errors or warnings

    **Errors:**
    - 400: Invalid CCX file format
    - 503: Operations service unavailable
    """
    # Stream to temp file to avoid holding full upload in ASGI memory during transfer.
    # CCX files are small ZIP exports (typically <10MB), so reading back into bytes
    # for queue serialization is acceptable — unlike source uploads which can be 10GB.
    import tempfile
    from pathlib import Path

    from chaoscypher_core.app_config import get_settings
    from chaoscypher_core.exceptions import ValidationError
    from chaoscypher_core.utils.disk import check_disk_space

    settings = get_settings()
    chunk_size = settings.batching.upload_chunk_size
    max_bytes = settings.batching.max_upload_bytes

    # Preflight free space and cap the streamed size so an oversized upload can
    # neither fill the data volume (temp write) nor spike RAM (read_bytes).
    check_disk_space(
        Path(str(settings.data_dir)),
        min_bytes=max_bytes + settings.batching.upload_disk_headroom_bytes,
    )

    size = 0
    tmp_path: Path | None = None
    try:
        # ``dir=`` is load-bearing: the preflight above measures free space on
        # ``settings.data_dir``, but a bare NamedTemporaryFile writes to
        # ``tempfile.gettempdir()``. In the shipped container those are
        # different filesystems (/data is the mounted volume, /tmp is not), so
        # the preflight was guarding a disk the write never touched. Same
        # expression as the preflight so the two cannot drift apart again.
        # No mkdir needed: the preflight above already stats this directory
        # (``check_disk_space`` calls ``shutil.disk_usage``), so reaching here
        # means it exists.
        tmp_dir = Path(str(settings.data_dir))
        # The create+write loop is INSIDE this try so the finally below
        # unlinks the partial file. It used to sit outside, so the ENOSPC the
        # preflight failed to prevent also stranded the partial file forever:
        # it lands in neither the orphan sweeper's tree nor its dir-only scan.
        with tempfile.NamedTemporaryFile(delete=False, suffix=".import", dir=tmp_dir) as tmp:
            tmp_path = Path(tmp.name)
            while chunk := await file.read(chunk_size):
                size += len(chunk)
                if size > max_bytes:
                    break  # stop reading; the temp file is unlinked in finally below
                tmp.write(chunk)

        if size > max_bytes:
            msg = f"Import exceeds max_upload_bytes={max_bytes}"
            raise ValidationError(msg, field="file")
        content = await asyncio.to_thread(tmp_path.read_bytes)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    return await export_service.queue_import(
        file_content=content, filename=file.filename or "unknown.ccx", merge=merge
    )


@router.post(
    "/by_sources",
    response_model=ExportResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **SERVICE_UNAVAILABLE_RESPONSE,
    },
)
async def create_export_by_sources(
    _: CurrentUsername,
    export_service: Annotated[ExportService, Depends(get_export_service)],
    source_ids: list[str] = Body(..., description="List of source UUIDs to include in export"),
    include_templates: bool = Query(True, description="Include templates linked to these sources"),
    include_embeddings: bool = Query(
        False, description="Include embedding vectors (for same-model migration)"
    ),
) -> ExportResponse:
    """Queue a source-filtered graph export as a .ccx file.

    **Creates an export containing only data related to specified sources.**

    This is useful when you want to export just the knowledge graph data that
    originated from specific documents/sources, along with their related entities,
    edges, and templates.

    **Request Body:**
    - `source_ids`: List of source UUIDs to include (required)

    **Query Parameters:**
    - `include_templates`: Include templates linked to or used by these sources
    - `include_embeddings`: Include embedding data in exported chunks

    **Export Includes:**
    - Entities that have citations from the specified sources
    - Edges where both endpoints are in the entity set (referential integrity)
    - Templates linked to the sources (via TemplateSourceAssignment)
    - Templates used by the exported entities
    - Source metadata, chunks, citations, and tags

    **Returns:**
    - 202 Accepted: Task queued with task_id for status tracking

    **How to Download:**
    1. Note the returned `task_id`
    2. Poll `GET /api/v1/queue/tasks/{task_id}` for status
    3. When status is "complete", download via `GET /api/v1/queue/tasks/{task_id}/result`
    """
    check_disk_space(Path(str(get_settings().data_dir)))
    return await export_service.queue_export_by_sources(
        source_ids=source_ids,
        include_templates=include_templates,
        include_embeddings=include_embeddings,
    )
