# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""API endpoints for Sources feature — Core CRUD & Upload.

Source CRUD (list, get, create, update, delete), file upload (single, batch, URL),
tag management, and DI factories.

Sub-routers (registered in main.py):
- extraction_api: Extraction pipeline, commitment, processing control
- chunks_api: Chunks, citations, entities, relationships, templates, LLM metrics
- vision_pages_api: Vision-pipeline per-page retry endpoints
"""

import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import structlog
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse

from chaoscypher_core.app_config import Settings, get_config_manager, get_settings
from chaoscypher_core.llm_queue import get_provider_factory
from chaoscypher_core.media_types import uploadable_extensions
from chaoscypher_core.models import AnalysisDepth, TagMatch
from chaoscypher_core.operations import queue_utils
from chaoscypher_core.operations.sources.processing import SourceFileValidators
from chaoscypher_core.services.sources import (
    SourceProcessingService as EngineSourceProcessingService,
)
from chaoscypher_core.services.sources.labels import validate_source_labels
from chaoscypher_core.utils.url_safety import validate_url_safety
from chaoscypher_cortex.features.sources.mappers import (
    add_duration_fields,
    build_domain_fingerprint_map,
    build_domain_icon_map,
    enrich_domain_changed,
    enrich_domain_icons,
)
from chaoscypher_cortex.features.sources.models import (
    BatchUploadError,
    BatchUploadResponse,
    DomainInfo,
    DomainListResponse,
    FilteringMode,
    OrphanTaskCleanupResponse,
    PaginatedSourcesResponse,
    ProcessingStatsResponse,
    RecoveryEventListResponse,
    RecoveryEventResponse,
    ReExtractRequest,
    SourceFormatsResponse,
    SourceImageInfo,
    SourceResponse,
    SourceSummaryResponse,
    SourceTagsEdit,
    SourceTagsResponse,
    SourceUpdate,
    TagResponse,
    UrlImportRequest,
    UrlImportResponse,
)
from chaoscypher_cortex.features.sources.packs import (
    DOMAIN_DESCRIPTION,
    PACKS_DESCRIPTION,
    forced_packs,
)
from chaoscypher_cortex.features.sources.service import SourceService
from chaoscypher_cortex.features.sources.tags_api import get_tag_service
from chaoscypher_cortex.features.sources.upload_service import UploadService
from chaoscypher_cortex.shared.api.dependencies import (
    PageParams,
)
from chaoscypher_cortex.shared.api.errors import (
    raise_if_not_found,
    resource_not_found_error,
    sanitize_filename,
)
from chaoscypher_cortex.shared.api.models import PaginationMetadata
from chaoscypher_cortex.shared.api.responses import (
    AUTH_ERROR_RESPONSES,
    COMMON_ERROR_RESPONSES,
    CONFLICT_RESPONSE,
    NOT_FOUND_RESPONSE,
    ErrorDetail,
)
from chaoscypher_cortex.shared.auth.dependencies import CurrentUsername
from chaoscypher_cortex.shared.repositories.bundle import (
    RepositoryBundle,
    get_repositories,
)


if TYPE_CHECKING:
    from chaoscypher_cortex.features.sources.tag_service import TagService

logger = structlog.get_logger(__name__)

router = APIRouter()


# ================================
# Dependency Injection Factories
# ================================


def get_source_service(
    repos: Annotated[RepositoryBundle, Depends(get_repositories)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SourceService:
    """Create SourceService with RepositoryBundle."""
    from chaoscypher_core.app_config.engine_factory import (
        build_engine_settings,
    )
    from chaoscypher_core.services.graph.management import (
        SourceService as EngineSourceService,
    )

    engine_service = EngineSourceService(
        repository=repos.adapter,
        database_name=repos.database_name,
        settings=build_engine_settings(settings),
    )

    return SourceService(
        engine_service,
        database_name=repos.database_name,
        settings=settings,
        storage_adapter=repos.adapter,
        graph_repository=repos.graph,
        search_repository=repos.search,
    )


def get_source_processing_service(
    repos: Annotated[RepositoryBundle, Depends(get_repositories)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> EngineSourceProcessingService:
    """Get SourceProcessingService instance for upload/extraction/commit operations."""
    config_manager = get_config_manager()
    factory = get_provider_factory()
    llm_provider = factory.get_chat_provider()

    validators = SourceFileValidators(
        source_manager=repos.adapter,
        llm_provider=llm_provider,
        database_name=repos.database_name,
    )

    return EngineSourceProcessingService(
        source_manager=repos.adapter,
        operations_manager=queue_utils,
        config_manager=config_manager,
        validators=validators,
    )


def get_upload_service(
    settings: Annotated[Settings, Depends(get_settings)],
    source_processing_service: Annotated[
        EngineSourceProcessingService, Depends(get_source_processing_service)
    ],
) -> UploadService:
    """FastAPI-dependency factory for UploadService (CC001)."""
    return UploadService(
        settings=settings,
        source_processing_service=source_processing_service,
    )


# ================================
# Source List & Global Endpoints
# ================================


@router.get(
    "",
    response_model=PaginatedSourcesResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
    },
)
async def list_sources(
    _: CurrentUsername,
    service: Annotated[SourceService, Depends(get_source_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    pagination: PageParams,
    source_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    enabled: Literal["enabled", "disabled"] | None = Query(default=None),
    search: str | None = Query(default=None),
    tag_id: str | None = Query(default=None),
    tags: list[str] = Query(
        default=[],
        description=(
            "Only sources carrying these tags, by name (repeat the parameter: "
            "?tags=alpha&tags=beta). Checked by the tag rule; a tag no source "
            "carries matches nothing."
        ),
    ),
    match: TagMatch = Query(
        default=TagMatch.ANY,
        description="any: sources carrying any of the tags; all: carrying every one.",
    ),
    in_site: bool | None = Query(
        default=None,
        description=(
            "true: only the pages of imported sites; false: only sources outside "
            "any site (the web UI lists a site as one row)."
        ),
    ),
) -> PaginatedSourcesResponse:
    """List all sources with filtering and pagination.

    Filters:
    - source_type: Filter by source type (pdf, text, csv, etc.)
    - status: Filter by processing_status (a ``SourceStatus`` value: pending,
      indexing, vision_pending, indexed, awaiting_confirmation, extracting,
      mcp_extracting, extracted, committing, committed, error)
    - enabled: Filter by enabled status ('enabled' or 'disabled')
    - search: Search in title, filename and origin_url
    - tag_id: Filter by tag ID
    - tags / match: Filter by tag names, any or all of them (400 on a tag the
      tag rule refuses)
    - in_site: Pages of imported sites only (true), or none of them (false).
      One site's pages: ``GET /sources/sites/{site_id}/pages``.
    """
    page, page_size = pagination
    result = service.list_sources_enriched(
        page=page,
        page_size=page_size,
        source_type=source_type,
        status=status,
        enabled=enabled,
        search=search,
        tag_id=tag_id,
        in_site=in_site,
        tags=tags,
        match=match,
    )
    return PaginatedSourcesResponse(
        data=[SourceSummaryResponse(**s) for s in result["sources"]],
        pagination=PaginationMetadata.for_page(
            total=result["total"], page=page, page_size=page_size
        ),
    )


@router.get(
    "/domains",
    response_model=DomainListResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
    },
)
async def list_domains(
    _: CurrentUsername,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DomainListResponse:
    """List available extraction domains for the current database.

    Returns built-in domains and any per-database custom domains. Each
    carries its ``role``: ``floor`` for the floor every source extracts with
    (``generic``), ``pack`` for a pack a source may add. Requests name packs
    only (``packs``); the floor is implied.

    **Returns:**
    - domains: List of available domains with name, description, builtin flag,
               role, extraction_density, and prompt_tokens for capacity calculation
    """
    from chaoscypher_core.app_config.engine_factory import build_engine_settings
    from chaoscypher_core.services.sources.engine.extraction.domains import (
        get_domain_registry,
    )
    from chaoscypher_core.services.sources.engine.extraction.domains.stack import (
        prompt_token_estimates,
    )

    engine_settings = build_engine_settings(settings)
    registry = get_domain_registry(engine_settings, database_name=settings.current_database)
    # Renders the prompts of the floor and of every pack.
    tokens = await asyncio.to_thread(prompt_token_estimates, registry, engine_settings)
    return DomainListResponse(
        domains=[
            DomainInfo(**d, prompt_tokens=tokens[d["name"]]) for d in registry.list_domain_info()
        ],
    )


@router.get(
    "/formats",
    response_model=SourceFormatsResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
    },
)
async def list_formats(
    _: CurrentUsername,
    settings: Annotated[Settings, Depends(get_settings)],
) -> SourceFormatsResponse:
    """List the file extensions an upload gets through with.

    An extension is listed when a loader reads it (a plugin's included) and
    ``batching.upload_content_type_allowlist`` holds a media type it travels
    as. A file with a listed extension can still be refused: for its size, or
    because the client labels it with a media type the allowlist does not hold.

    **Returns:**
    - extensions: Lower-case extensions with their dot, sorted
    """
    from chaoscypher_core.app_config.engine_factory import build_engine_settings
    from chaoscypher_core.services.sources.loaders import get_loader_registry

    # Loader discovery reads the plugin folder on its first call.
    registry = await asyncio.to_thread(get_loader_registry, build_engine_settings(settings))
    return SourceFormatsResponse(
        extensions=uploadable_extensions(
            registry.list_supported_extensions(),
            settings.batching.upload_content_type_allowlist,
        )
    )


@router.get(
    "/stats",
    response_model=ProcessingStatsResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
    },
)
async def get_processing_stats(
    _: CurrentUsername,
    source_processing_service: Annotated[
        EngineSourceProcessingService, Depends(get_source_processing_service)
    ],
) -> ProcessingStatsResponse:
    """Get processing statistics.

    **Returns:**
    - Total files uploaded
    - Files by status
    - Success/failure rates
    - Other metrics
    """
    return ProcessingStatsResponse(**source_processing_service.get_stats())


@router.post(
    "/url",
    response_model=UrlImportResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def import_url(
    _: CurrentUsername,
    request: UrlImportRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> UrlImportResponse:
    """Import a source from a URL.

    Validates the URL and enqueues an ``OP_FETCH_URL`` job on the
    operations queue. The worker fetches the page, extracts clean
    content as markdown, and feeds it through the standard upload
    pipeline (indexing → extraction → commit). The route returns
    immediately so a slow remote server cannot stall the connection.

    **Request Body:**
    - `url`: URL to import (required, must start with http:// or https://)
    - `extract_entities`: Extract entities and relationships (default: True)
    - `analysis_depth`: Extraction depth - quick or full (default: full)
    - `enable_normalization`: Enable content normalization (default: True)
    - `packs`: Force the packs (optional; `[]` is the floor alone)
    - `domain`: One pack, the single-element form of `packs` (optional)
    - `auto_confirm`: Bypass the domain-confirmation gate (default: False).
    - `tags`: Tags the page's document gets, by name (422 on a tag the tag rule refuses)
    - `summary`: The page's summary (400 when too long)

    **Returns 202 Accepted** with the queue task id. Poll the source
    list (or task status) to observe the fetch + indexing progress.

    **Errors:**
    - 400: Invalid URL (blocked scheme, loopback, or cloud metadata)
    - 409: LLM provider has not been verified (``LLM_NOT_VERIFIED``)
    """
    from chaoscypher_core.services.llm import require_extraction_ready

    await require_extraction_ready(settings)

    # Strict policy: block loopback/private/reserved in addition to metadata,
    # closing the DNS-rebinding window for user-submitted URLs.
    if not validate_url_safety(request.url, strict=True):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ErrorDetail(
                code="VALIDATION_FAILED",
                message="URL is not allowed (blocked scheme or cloud metadata endpoint)",
            ).model_dump(),
        )
    validate_source_labels(
        tags=request.tags,
        summary=request.summary,
        max_summary_chars=settings.source_processing.summary_max_chars,
    )

    task_id = await queue_utils.queue_fetch_url(
        url=request.url,
        options=request.upload_options(),
        database_name=settings.current_database,
        priority=settings.priorities.background,
    )
    return UrlImportResponse(task_id=task_id, url=request.url, status="queued")


# ============================================================================
# Image serving (MUST be before /{source_id} catch-all to avoid route conflict)
# ============================================================================


_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_IMAGE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}\.png$")


def _validate_source_id(source_id: str) -> None:
    """Reject source IDs that aren't safe URL/path tokens.

    Raises 404 (not 400) so we don't leak which IDs exist vs which
    are structurally invalid.
    """
    if not _SOURCE_ID_RE.match(source_id):
        raise resource_not_found_error("source", source_id)


def _validate_image_filename(filename: str) -> None:
    """Reject filenames that aren't simple <name>.png tokens."""
    if not _IMAGE_FILENAME_RE.match(filename):
        raise resource_not_found_error("image", filename)


def _images_root(settings: Settings) -> Path:
    """The current database's rendered-image root — fixed, never caller-derived."""
    return Path(str(settings.data_dir)) / "databases" / settings.current_database / "images"


@router.get(
    "/{source_id}/images",
    response_model=list[SourceImageInfo],
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def list_source_images(
    _: CurrentUsername,
    source_id: str,
    settings: Annotated[Settings, Depends(get_settings)],
) -> list[SourceImageInfo]:
    """List available rendered page images for a source document."""
    _validate_source_id(source_id)
    images_dir = _images_root(settings) / source_id

    def _scan_images() -> list[SourceImageInfo]:
        """Glob the source's image directory and project to SourceImageInfo entries."""
        if not images_dir.exists():
            return []
        return [
            SourceImageInfo(
                filename=img_file.name,
                url=f"/sources/{source_id}/images/{img_file.name}",
            )
            for img_file in sorted(images_dir.glob("*.png"))
        ]

    return await asyncio.to_thread(_scan_images)


@router.get(
    "/{source_id}/images/{filename}",
    response_class=FileResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def get_source_image(
    _: CurrentUsername,
    source_id: str,
    filename: str,
    settings: Annotated[Settings, Depends(get_settings)],
) -> FileResponse:
    """Serve a rendered page image for a source document.

    Returns the raw PNG bytes via FastAPI's ``FileResponse`` — no Pydantic
    response model applies to binary file downloads.

    Defense-in-depth: although nginx ``auth_request`` gates this route
    in production, we also enforce ``CurrentUsername``, validate
    ``source_id``/``filename`` against strict regexes, and check that the
    resolved file sits exactly one source directory below the fixed images
    root — anchored on that root, not on a directory built from
    ``source_id``, so a traversal in either token cannot pass it.
    """
    _validate_source_id(source_id)
    _validate_image_filename(filename)

    images_root = _images_root(settings).resolve()
    image_path = (images_root / source_id / filename).resolve()

    if image_path.parent.parent != images_root:
        raise resource_not_found_error("image", filename)

    raise_if_not_found(await asyncio.to_thread(image_path.is_file), "Image not found")
    return FileResponse(str(image_path), media_type="image/png")


# ================================
# Source Detail & CRUD Endpoints
# ================================


@router.get(
    "/{source_id}",
    response_model=SourceResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def get_source(
    _: CurrentUsername,
    source_id: str,
    service: Annotated[SourceService, Depends(get_source_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Get a source by ID."""
    source = raise_if_not_found(service.get_source(source_id), "Source not found")
    add_duration_fields(source)

    # Enrich with domain icon
    domain_icons = build_domain_icon_map(settings, settings.current_database)
    enrich_domain_icons([source], domain_icons)

    enrich_domain_changed(
        [source], build_domain_fingerprint_map(settings, settings.current_database)
    )

    return source


@router.post(
    "",
    response_model=SourceResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def upload_file(
    _: CurrentUsername,
    upload_service: Annotated[UploadService, Depends(get_upload_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    file: UploadFile = File(..., description="File to upload"),
    extract_entities: bool = Form(True, description="Extract entities and relationships"),
    analysis_depth: AnalysisDepth = Form("full", description="Extraction depth (quick/full)"),
    enable_normalization: bool | None = Form(
        None,
        description="Enable content normalization (encoding fixes, whitespace cleanup, "
        "OCR cleaning). Defaults on for prose files (PDF, Markdown, audio); "
        "defaults off for structured formats (CSV, JSON, TSV, JSONL, NDJSON, XML). "
        "Explicitly set to override.",
    ),
    domain: str | None = Form(None, description=DOMAIN_DESCRIPTION),
    packs: list[str] | None = Form(
        None, description=PACKS_DESCRIPTION + " Repeat the field for several packs."
    ),
    skip_duplicates: bool = Form(
        False,
        description="Skip upload if identical content already exists (by SHA-256 hash).",
    ),
    enable_vision: bool | None = Form(
        None,
        description="Enable vision processing for images in PDFs and image files. "
        "None=auto (uses vision if model configured), True=force, False=skip.",
    ),
    content_filtering: bool = Form(
        True,
        description="Filter non-essential content from entity extraction. "
        "Filtered content remains searchable.",
    ),
    auto_confirm: bool = Form(
        False,
        description="Bypass the domain-confirmation gate and proceed with the "
        "auto-detected domain. When False (default) an auto-domain source is "
        "parked at 'awaiting_confirmation' after indexing for human review.",
    ),
    filtering_mode: FilteringMode | None = Form(
        None,
        description="Filtering preset override. None = domain default.",
    ),
    enable_direction_correction: bool | None = Form(
        None,
        description=(
            "Phase 4 (2026-05-08): when True, misdirected relationships are "
            "swapped to fix source/target order. When False, they are dropped. "
            "None = use domain config / global default (True)."
        ),
    ),
    protect_orphans: bool | None = Form(
        None,
        description=(
            "Phase 4 (2026-05-08): when True, orphan entities (no relationships) "
            "are kept. When False, they are dropped before commit. "
            "None = use domain config / global default (False)."
        ),
    ),
    enable_inverse_relationships: bool | None = Form(
        None,
        description=(
            "Phase 6 (2026-05-08): when False, inverse edges are NOT created during "
            "commit. When True (or None), domain-declared inverse pairs are added. "
            "None = use global default (True)."
        ),
    ),
    max_entity_degree_override: int | None = Form(
        None,
        gt=0,
        description=(
            "Phase 6 (2026-05-08): hard cap on relationships per entity for this source. "
            "Overrides domain config and ExtractionSettings.max_entity_degree. "
            "None = use domain / global default."
        ),
    ),
    tags: list[str] | None = Form(
        None,
        description=(
            "Tags the document gets, by name; repeat the field for several. "
            "Checked by the tag rule before the source exists (400 on a refusal)."
        ),
    ),
    summary: str | None = Form(
        None, description="The document's summary (cleaned; 400 when too long)."
    ),
) -> dict[str, Any]:
    """Upload a file to create a new source.

    **Returns 202 Accepted** immediately for non-blocking upload.

    **Returns 409** with one of:
    - ``LLM_NOT_VERIFIED`` — the selected provider hasn't been verified
      yet. Open Settings → LLM and click Test.
    - ``EXTRACTION_MODEL_MISSING`` — the configured Ollama chat /
      extraction / vision model isn't pulled on any reachable instance.
      ``details.missing_models`` lists the offenders.

    ``enable_normalization`` is tri-state at the API boundary:
    ``True`` / ``False`` are explicit user overrides; ``None`` means
    "use the per-file-type default" and is preserved on the source row
    so the indexing handler resolves it at extraction time. Resolving
    at the route was the legacy path; the row-canonical model (W1,
    2026-05-07) makes the handler the single resolution site so URL
    imports and CLI uploads share the same semantics as multipart
    uploads.
    """
    from chaoscypher_core.services.llm import require_extraction_ready

    await require_extraction_ready(settings)
    # ``packs`` (repeated field) or ``domain`` (one element); ``__auto__`` (and
    # empty) means "no forced packs" so the confirmation gate engages instead
    # of forcing a bogus domain + bypass. The one reading every route shares.
    forced = forced_packs(packs, domain)
    return await upload_service.upload_single(
        file=file,
        safe_filename=sanitize_filename(file.filename),
        extract_entities=extract_entities,
        analysis_depth=analysis_depth,
        enable_normalization=enable_normalization,
        forced_packs=forced,
        skip_duplicates=skip_duplicates,
        enable_vision=enable_vision,
        content_filtering=content_filtering,
        auto_confirm=auto_confirm,
        filtering_mode=filtering_mode,
        enable_direction_correction=enable_direction_correction,
        protect_orphans=protect_orphans,
        enable_inverse_relationships=enable_inverse_relationships,
        max_entity_degree_override=max_entity_degree_override,
        tags=tags,
        summary=summary,
    )


@router.post(
    "/batch",
    response_model=BatchUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def upload_batch(
    _: CurrentUsername,
    upload_service: Annotated[UploadService, Depends(get_upload_service)],
    settings: Annotated[Settings, Depends(get_settings)],
    files: list[UploadFile] = File(..., description="Files to upload"),
    extract_entities: bool = Form(True, description="Extract entities and relationships"),
    analysis_depth: AnalysisDepth = Form("full", description="Extraction depth (quick/full)"),
    enable_normalization: bool | None = Form(
        None,
        description="Enable content normalization (encoding fixes, whitespace cleanup, "
        "OCR cleaning). Defaults on for prose files; defaults off for structured formats "
        "(CSV, JSON, TSV, JSONL, NDJSON, XML). Explicitly set to override per-batch.",
    ),
    domain: str | None = Form(None, description=DOMAIN_DESCRIPTION),
    packs: list[str] | None = Form(
        None, description=PACKS_DESCRIPTION + " Repeat the field for several packs."
    ),
    skip_duplicates: bool = Form(
        False,
        description="Skip files whose content already exists (by SHA-256 hash).",
    ),
    enable_vision: bool | None = Form(
        None,
        description="Enable vision processing for images in PDFs and image files. "
        "None=auto (uses vision if model configured), True=force, False=skip.",
    ),
    content_filtering: bool = Form(
        True,
        description="Filter non-essential content from entity extraction. "
        "Filtered content remains searchable.",
    ),
    auto_confirm: bool = Form(
        False,
        description="Bypass the domain-confirmation gate and proceed with the "
        "auto-detected domain. When False (default) an auto-domain source is "
        "parked at 'awaiting_confirmation' after indexing for human review.",
    ),
    filtering_mode: FilteringMode | None = Form(
        None,
        description="Filtering preset override. None = domain default.",
    ),
    enable_direction_correction: bool | None = Form(
        None,
        description=(
            "Phase 4 (2026-05-08): when True, misdirected relationships are "
            "swapped to fix source/target order. When False, they are dropped. "
            "None = use domain config / global default (True)."
        ),
    ),
    protect_orphans: bool | None = Form(
        None,
        description=(
            "Phase 4 (2026-05-08): when True, orphan entities (no relationships) "
            "are kept. When False, they are dropped before commit. "
            "None = use domain config / global default (False)."
        ),
    ),
    enable_inverse_relationships: bool | None = Form(
        None,
        description=(
            "Phase 6 (2026-05-08): when False, inverse edges are NOT created during "
            "commit. When True (or None), domain-declared inverse pairs are added. "
            "None = use global default (True)."
        ),
    ),
    max_entity_degree_override: int | None = Form(
        None,
        gt=0,
        description=(
            "Phase 6 (2026-05-08): hard cap on relationships per entity for this source. "
            "Overrides domain config and ExtractionSettings.max_entity_degree. "
            "None = use domain / global default."
        ),
    ),
    tags: list[str] | None = Form(
        None,
        description=(
            "Tags every file's document gets, by name; repeat the field for several. "
            "Checked once before any file is written (400 on a refusal). A batch "
            "takes no summary: one does not describe many files."
        ),
    ),
) -> BatchUploadResponse:
    """Upload multiple files to create new sources.

    **Returns 202 Accepted** immediately for non-blocking batch upload.

    Returns 409 ``LLM_NOT_VERIFIED`` if the LLM provider has not been
    verified — the whole batch is refused; the frontend prompts the
    operator to configure their LLM and retry. Returns 409
    ``EXTRACTION_MODEL_MISSING`` if a configured Ollama model is not
    pulled on any reachable instance.
    """
    from chaoscypher_core.services.llm import require_extraction_ready

    await require_extraction_ready(settings)
    # ``packs`` (repeated field) or ``domain`` (one element); ``__auto__`` (and
    # empty) means "no forced packs" so the confirmation gate engages instead
    # of forcing a bogus domain + bypass. The one reading every route shares.
    forced = forced_packs(packs, domain)
    successes, errors = await upload_service.upload_batch(
        files=files,
        sanitize_filename=sanitize_filename,
        extract_entities=extract_entities,
        analysis_depth=analysis_depth,
        enable_normalization=enable_normalization,
        forced_packs=forced,
        skip_duplicates=skip_duplicates,
        enable_vision=enable_vision,
        content_filtering=content_filtering,
        auto_confirm=auto_confirm,
        filtering_mode=filtering_mode,
        enable_direction_correction=enable_direction_correction,
        protect_orphans=protect_orphans,
        enable_inverse_relationships=enable_inverse_relationships,
        max_entity_degree_override=max_entity_degree_override,
        tags=tags,
    )
    return BatchUploadResponse(
        uploaded=len(successes),
        failed=len(errors),
        files=[SourceResponse(**s) for s in successes],
        errors=[BatchUploadError(filename=fn, error=msg) for fn, msg in errors],
    )


@router.patch(
    "/{source_id}",
    response_model=SourceResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def update_source(
    _: CurrentUsername,
    source_id: str,
    source_data: SourceUpdate,
    service: Annotated[SourceService, Depends(get_source_service)],
) -> dict[str, Any]:
    """Update a source.

    ``summary`` sets the summary (cleaned; 400 when too long) and ``""``
    clears it; omitted, the summary is kept.
    """
    source = service.update_source(
        source_id=source_id,
        title=source_data.title,
        processing_status=source_data.processing_status,
        enabled=source_data.enabled,
        user_metadata=source_data.user_metadata,
        summary=source_data.summary,
    )
    return raise_if_not_found(source, "Source not found")


@router.delete(
    "/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def delete_source(
    _: CurrentUsername,
    source_id: str,
    service: Annotated[SourceService, Depends(get_source_service)],
) -> None:
    """Delete a source (hard delete).

    WARNING: This will cascade delete all chunks and citations!

    The service call is offloaded to a thread to avoid blocking the event
    loop during ``shutil.rmtree`` on the source image directory.
    """
    success = await asyncio.to_thread(service.delete_source, source_id)
    raise_if_not_found(success, "Source not found")


@router.post(
    "/{source_id}/retry",
    response_model=SourceResponse,
    status_code=status.HTTP_200_OK,
    responses={
        **COMMON_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
    },
)
async def retry_source(
    _: CurrentUsername,
    source_id: str,
    service: Annotated[SourceService, Depends(get_source_service)],
) -> SourceResponse:
    """Manually retry an errored source.

    Resets the source to the appropriate pre-failure state (based on
    ``error_stage``) and dispatches the next queue task so processing
    resumes immediately. Clears ``error_message``, ``error_stage``, and
    ``recovery_attempts``.

    **Routing by error_stage:**
    - ``commit`` → reset to ``extracted`` (retry commit only)
    - ``extraction`` → reset to ``indexed`` (retry extraction)
    - ``indexing`` / ``recovery_exhausted`` / other → reset to ``pending``

    **Returns 409 Conflict** if the source is not in the ``error`` state.
    """
    return await service.retry_source(source_id)


@router.post(
    "/{source_id}/re_extract",
    response_model=SourceResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **COMMON_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
        **CONFLICT_RESPONSE,
    },
)
async def reextract_source(
    _: CurrentUsername,
    source_id: str,
    service: Annotated[SourceService, Depends(get_source_service)],
    overrides: ReExtractRequest | None = None,
) -> SourceResponse:
    """Manually re-run entity extraction on a source (audit fix #F49).

    Distinct from ``/retry``:

    - **Retry** preserves the cached ``commit_payload`` and re-runs only
      the failed stage (cheap — no LLM tokens spent on commit-only
      retries).
    - **Re-extract** discards the cached payload and any extraction
      results, resets the source to ``indexed``, and re-runs the LLM
      extraction (expensive — costs LLM tokens).

    Allowed transitions:

    - ``committed`` → atomic delete-graph-artifacts + reset to
      ``indexed`` + re-extract.
    - ``error`` whose failed stage is ``extraction`` / ``commit`` /
      ``after_commit`` → reset to ``indexed``, clear payload, re-extract.
    - ``indexed`` / ``extracted`` / ``extracting`` / ``mcp_extracting`` /
      ``committing`` → forcibly reset to ``indexed``, clear payload,
      re-extract.

    Rejected:

    - ``pending`` / ``indexing`` / ``vision_pending`` /
      ``awaiting_confirmation`` → 400; the source has no extraction to
      re-run yet — wait for indexing to complete (or confirm the domain).
    - ``error`` from ``indexing`` / ``url_fetch`` / an unknown stage → 400;
      there are no complete chunks, so use ``/retry`` (restarts at
      ``pending``).

    **Optional body (added 2026-08-04).** Send any subset of
    ``auto_analyze``, ``enable_normalization``, ``enable_vision``,
    ``content_filtering`` and ``filtering_mode`` to override the source's
    persisted upload settings **for this run only** — the source row is not
    modified. Omitted fields fall through to the persisted values, so sending
    no body preserves the previous behaviour exactly. Before this the handler
    declared no body model and FastAPI discarded any JSON silently, returning
    ``202`` for a re-extraction that used the old settings.
    """
    return await service.reextract_source(
        source_id,
        overrides=overrides.model_dump(exclude_none=True) if overrides else None,
    )


@router.get(
    "/{source_id}/recovery_events",
    response_model=RecoveryEventListResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def list_source_recovery_events(
    _: CurrentUsername,
    source_id: str,
    service: Annotated[SourceService, Depends(get_source_service)],
    pagination: PageParams,
) -> RecoveryEventListResponse:
    """Return the recovery audit trail for a source (paginated).

    Backs the source detail page's recovery panel so operators can
    see which recoveries fired, when, why, and what was dispatched —
    instead of grepping container logs.

    **Returns:** events newest first in the standard
    ``{data, pagination}`` envelope (``?page=&page_size=``).
    """
    if service.get_source(source_id) is None:
        raise resource_not_found_error("source", source_id)

    page, page_size = pagination
    result = service.list_recovery_events(source_id, page=page, page_size=page_size)
    return RecoveryEventListResponse(
        data=[RecoveryEventResponse(**r) for r in result["events"]],
        pagination=PaginationMetadata.for_page(
            total=result["total"], page=page, page_size=page_size
        ),
    )


# ================================
# Admin / Maintenance Endpoints
# ================================


@router.post(
    "/cleanup/orphan_tasks",
    response_model=OrphanTaskCleanupResponse,
    status_code=status.HTTP_200_OK,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
    },
)
async def cleanup_orphan_tasks(
    _: CurrentUsername,
    service: Annotated[SourceService, Depends(get_source_service)],
) -> OrphanTaskCleanupResponse:
    """Trigger immediate cleanup of orphaned chunk tasks.

    Deletes chunk_extraction_tasks rows with status='orphaned' and
    created_at older than the configured retention period (default 7 days,
    via SourceRecoverySettings.orphan_task_retention_days).

    Also runs periodically as a worker background loop. Use this
    endpoint for ad-hoc cleanup after bulk operations or during
    debugging.
    """
    result = service.cleanup_orphan_tasks()
    return OrphanTaskCleanupResponse(**result)


# ================================
# Tag Endpoints
# ================================


@router.get(
    "/{source_id}/tags",
    response_model=list[TagResponse],
    responses={
        **COMMON_ERROR_RESPONSES,
    },
)
async def get_source_tags(
    _: CurrentUsername,
    source_id: str,
    service: Annotated[TagService, Depends(get_tag_service)],
) -> list[dict[str, Any]]:
    """Get all tags assigned to a source."""
    return service.get_source_tags(source_id)


@router.patch(
    "/{source_id}/tags",
    response_model=SourceTagsResponse,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def edit_source_tags(
    _: CurrentUsername,
    source_id: str,
    edit: SourceTagsEdit,
    service: Annotated[TagService, Depends(get_tag_service)],
) -> SourceTagsResponse:
    """Add, remove or replace a source's tags by name; returns its tags after, sorted.

    ``add`` adds, ``remove`` takes away (a tag the source lacks is a no-op),
    ``replace`` makes the list the whole set (``[]`` clears it). Every name is
    checked by the tag rule (422); ``replace`` with ``add`` or ``remove`` is a
    422; a ``replace`` over 32 tags, or an ``add``/``remove`` that would raise
    the count past 32, is a 400; an unknown source is a 404.
    """
    tags = service.edit_source_tags(
        source_id, add=edit.add, remove=edit.remove, replace=edit.replace
    )
    return SourceTagsResponse(source_id=source_id, tags=tags)


@router.post(
    "/{source_id}/tags/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def assign_tag_to_source(
    _: CurrentUsername,
    source_id: str,
    tag_id: str,
    service: Annotated[TagService, Depends(get_tag_service)],
) -> None:
    """Add the tag with id ``tag_id`` to a source, through the same edit as PATCH ``/tags``.

    The 32-tag cap (400), the memory rule (400) and an unknown source or tag
    (404) apply as for a by-name add; a tag the source already has is a no-op.
    """
    service.assign_tag(source_id, tag_id)


@router.delete(
    "/{source_id}/tags/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        **COMMON_ERROR_RESPONSES,
        **AUTH_ERROR_RESPONSES,
        **NOT_FOUND_RESPONSE,
    },
)
async def unassign_tag_from_source(
    _: CurrentUsername,
    source_id: str,
    tag_id: str,
    service: Annotated[TagService, Depends(get_tag_service)],
) -> None:
    """Unassign a tag from a source."""
    success = service.unassign_tag(source_id, tag_id)
    raise_if_not_found(success, "Tag assignment not found")


# (Image serving routes are above /{source_id} to avoid route conflicts)
