---
title: Sources API
description: REST API for uploading, processing, tagging, and monitoring document sources — files, URLs, and archives — through the full extraction pipeline.
---

# Sources API

Manage document sources -- upload, process, tag, and monitor extraction.

All endpoints are prefixed with `/api/v1/sources` unless noted otherwise.

:::tip[Related pages]

- [User guide: Sources](../../user-guide/sources.md) — how to upload and manage sources in the UI, CLI, and Python SDK
- [Architecture: Extraction Pipeline](../../architecture/extraction-pipeline/overview.md) — how the multi-stage pipeline works internally

:::

---

## Upload & Import

### Upload Single File

```
POST /api/v1/sources
```

Upload a document via multipart form data. Returns `202 Accepted` immediately while
indexing and extraction run in the background.

```bash
curl -X POST http://localhost/api/v1/sources \
  -F "file=@document.pdf"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file` | file | **Yes** | -- | Document file to upload |
| `extract_entities` | bool | No | `true` | Run entity extraction after indexing |
| `analysis_depth` | string | No | `full` | Extraction depth: `full` or `quick` |
| `packs` | string[] | No | `null` | The packs to extract with, on the floor every source has (repeat the form field for several: `-F packs=historical -F packs=literary`). Detected if omitted (with no `domain`). |
| `domain` | string | No | `null` | One pack, the single-element form of `packs` (e.g. `technical`; `generic` is the floor alone, `__auto__` detects). Do not send both. |
| `auto_confirm` | bool | No | `false` | Bypass the domain-confirmation gate. When `false` and no `domain` is forced, the source parks at `awaiting_confirmation` after indexing until confirmed via [`POST /sources/{id}/confirmation`](#confirm-domain-extraction-gate). |
| `enable_normalization` | bool | No | auto | Normalize content on upload (encoding fixes, whitespace, OCR cleaning). Auto: on for prose files, off for structured formats (CSV, JSON, TSV, JSONL, NDJSON, XML); explicit `true`/`false` overrides. |
| `enable_vision` | bool | No | auto-detect | Enable vision processing for images in PDFs and image files. Default: auto-detect based on vision model configuration. |
| `content_filtering` | bool | No | `true` | Filter non-essential content (TOC, legal, boilerplate) from entity extraction. Filtered content remains searchable via RAG. |
| `filtering_mode` | string | No | domain default | Strictness of post-extraction filters: `unfiltered`, `minimal`, `lenient`, `balanced`, `strict`, `maximum`. Omitted = the domain's default; an explicit value overrides. See [Filtering Modes](../filtering-modes.md). |
| `skip_duplicates` | bool | No | `false` | Skip upload if identical content already exists (by SHA-256 hash) |
| `enable_direction_correction` | bool | No | `null` | When `true`, misdirected relationships are swapped to fix source/target order; when `false`, they are dropped. `null` = domain config / global default (`true`). |
| `protect_orphans` | bool | No | `null` | Orphan entities (no relationships) that carry a description or an evidence sentence are always committed, flagged `properties.orphan`. When `true`, the ones carrying neither are kept (flagged) too; when `false`, those are dropped before commit. `null` = domain config / global default (`false`). |
| `enable_inverse_relationships` | bool | No | `null` | When `false`, inverse edges are not created during commit. `null` = global default (`true`). |
| `max_entity_degree_override` | int | No | `null` | Hard cap on relationships per entity for this source. `null` = domain / global default. |
| `tags` | string[] | No | `null` | Tags by name (repeat the form field: `-F tags=research -F tags=q3`). Checked by the [tag rule](../../user-guide/sources.md#tags); a refused tag is a `400` and nothing is stored. With `skip_duplicates` hitting an existing document, they are added to its tags. |
| `summary` | string | No | `null` | The document's one-line summary, folded to one line; used instead of a model-written one. Longer than `source_processing.summary_max_chars` is a `400`. |

:::info[Upload settings are persistent]

`auto_analyze`, `enable_normalization`, `enable_vision`, `content_filtering`, and `filtering_mode` are persisted on the source row at upload time. Recovery, retry, and re-extract reuse the persisted values by default — clients only re-pass them when they want to override.

:::

**Response** `202 Accepted` -- [SourceResponse](#sourceresponse)

```json
{
  "id": "src_abc123",
  "filename": "document.pdf",
  "file_type": "pdf",
  "file_size": 204800,
  "status": "pending",
  "enabled": true,
  "extraction_depth": "full",
  "summary": null,
  "created_at": "2026-03-09T12:00:00",
  "updated_at": "2026-03-09T12:00:00"
}
```

Key fields shown above. The full response includes lifecycle timestamps (`indexing_*`, `extraction_*`, `commit_*`), LLM metrics (`llm_total_calls`, `llm_total_input_tokens`, etc.), and progress fields (`current_step`, `step_description`) — all initially `null` or `0`. See [SourceResponse](#sourceresponse) for the complete schema.

:::tip[Polling for progress]

Use `GET /api/v1/sources/{id}` to poll the source status as it transitions
through `pending` -> `indexing` -> (`awaiting_confirmation` ->) `indexed` -> `extracting` -> `extracted` -> `committing` -> `committed`.

The `awaiting_confirmation` step occurs when no `domain` is forced and `auto_confirm` is `false` (the default): the source parks after indexing until its detected domain is confirmed via [Confirm Domain](#confirm-domain-extraction-gate).

:::

---

### Batch Upload

```
POST /api/v1/sources/batch
```

Upload multiple files simultaneously. Returns `202 Accepted`.

```bash
curl -X POST http://localhost/api/v1/sources/batch \
  -F "files=@doc1.pdf" \
  -F "files=@doc2.pdf"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `files` | file[] | **Yes** | -- | Multiple document files |
| `extract_entities` | bool | No | `true` | Run entity extraction after indexing |
| `analysis_depth` | string | No | `full` | Extraction depth: `full` or `quick` |
| `enable_normalization` | bool | No | auto | Normalize content on upload (auto: on for prose, off for CSV/JSON/TSV/JSONL/NDJSON/XML; explicit `true`/`false` overrides) |
| `enable_vision` | bool | No | auto-detect | Enable vision processing for images in PDFs and image files |
| `packs` | string[] | No | `null` | The packs to extract with (repeat the form field for several). Detected if omitted. |
| `domain` | string | No | `null` | One pack, the single-element form of `packs` |
| `auto_confirm` | bool | No | `false` | Bypass the domain-confirmation gate. When `false` and no `domain` is forced, each source parks at `awaiting_confirmation` after indexing until confirmed. |
| `content_filtering` | bool | No | `true` | Filter non-essential content (TOC, legal, boilerplate) from entity extraction. Filtered content remains searchable via RAG. |
| `filtering_mode` | string | No | domain default | Strictness of post-extraction filters (explicit value overrides the domain default). See [Filtering Modes](../filtering-modes.md). |
| `skip_duplicates` | bool | No | `false` | Skip files whose content already exists |
| `enable_direction_correction` | bool | No | `null` | Swap (`true`) or drop (`false`) misdirected relationships. `null` = domain / global default. |
| `protect_orphans` | bool | No | `null` | Keep (`true`) or drop (`false`) the orphan entities that carry no description or evidence; an orphan that carries either is always kept, flagged. `null` = domain / global default. |
| `enable_inverse_relationships` | bool | No | `null` | When `false`, inverse edges are not created during commit. `null` = global default (`true`). |
| `max_entity_degree_override` | int | No | `null` | Hard cap on relationships per entity for these sources. `null` = domain / global default. |
| `tags` | string[] | No | `null` | Tags every file gets, by name (repeat the form field). A refused tag is a `400` before any file is written. The batch takes no `summary`: one does not describe many files. |

**Response** `202 Accepted`

```json
{
  "uploaded": 2,
  "failed": 0,
  "files": [
    { "id": "src_abc123", "filename": "doc1.pdf", "status": "pending", "..." : "..." },
    { "id": "src_def456", "filename": "doc2.pdf", "status": "pending", "..." : "..." }
  ],
  "errors": []
}
```

Each item in `files` is a full [SourceResponse](#sourceresponse). When a file fails,
it appears in `errors` instead:

```json
{
  "uploaded": 1,
  "failed": 1,
  "files": [ { "..." : "..." } ],
  "errors": [
    { "filename": "bad.xyz", "error": "Unsupported file type" }
  ]
}
```

:::warning[Batch size limit]

Returns `400` if the number of files exceeds the configured `max_upload_files` limit.

:::

---

### Import from URL

```
POST /api/v1/sources/url
```

Fetch a web page, extract clean markdown content, and process it through the standard
file pipeline.

```bash
curl -X POST http://localhost/api/v1/sources/url \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com/article"}'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `url` | string | **Yes** | -- | URL to import (must start with `http://` or `https://`) |
| `extract_entities` | bool | No | `true` | Run entity extraction after indexing |
| `analysis_depth` | string | No | `full` | Extraction depth: `full` or `quick` |
| `enable_normalization` | bool | No | auto | Normalize content on upload (auto: on for prose, off for structured formats; explicit `true`/`false` overrides) |
| `enable_vision` | bool | No | `true` | Enable vision processing for images in fetched HTML / PDFs |
| `packs` | string[] | No | `null` | The packs to extract with (`[]` is the floor alone). Detected if omitted. |
| `domain` | string | No | `null` | One pack, the single-element form of `packs` |
| `auto_confirm` | bool | No | `false` | Bypass the domain-confirmation gate. When `false` and no `domain` is forced, the imported source parks at `awaiting_confirmation` after indexing until confirmed. |
| `content_filtering` | bool | No | `true` | Filter non-essential content from entity extraction. Filtered content remains searchable via RAG. |
| `filtering_mode` | string | No | domain default | Strictness of post-extraction filters (explicit value overrides the domain default). See [Filtering Modes](../filtering-modes.md). |
| `skip_duplicates` | bool | No | `false` | Skip if identical content exists |
| `enable_direction_correction` | bool | No | `null` | Swap (`true`) or drop (`false`) misdirected relationships. `null` = domain / global default. |
| `protect_orphans` | bool | No | `null` | Keep (`true`) or drop (`false`) the orphan entities that carry no description or evidence; an orphan that carries either is always kept, flagged. `null` = domain / global default. |
| `enable_inverse_relationships` | bool | No | `null` | When `false`, inverse edges are not created during commit. `null` = global default (`true`). |
| `max_entity_degree_override` | int | No | `null` | Hard cap on relationships per entity for this source. `null` = domain / global default. |
| `tags` | string[] | No | `[]` | Tags the page's document gets, by name. A refused tag is a `422` with the rule's message. |
| `summary` | string | No | `null` | The page's one-line summary. Too long is a `400`, before the fetch is queued. |

:::note[URL fetcher Content-Type validation]

The URL fetcher validates the upstream `Content-Type` against the same allowlist used for direct file uploads (`batching.upload_content_type_allowlist`). It honors any `charset=…` parameter in the response header and routes binary responses (PDF, ZIP, DOCX, etc.) to the binary loader path so `application/pdf` URLs are no longer mishandled as HTML.

:::

**Response** `202 Accepted` -- `UrlImportResponse`

The fetch is queued on the operations worker; no source row exists yet when
the route returns. Poll `GET /api/v1/queue/tasks/{task_id}` (or the source
list) to observe the fetch + indexing progress and find the resulting source
(its `source_type` will be `webpage` and `origin_url` the imported URL).

```json
{
  "task_id": "task_abc123",
  "url": "https://example.com/article",
  "status": "queued"
}
```

| Status | Description |
|--------|-------------|
| `400` | Invalid URL (blocked scheme, loopback address, or cloud metadata endpoint) |
| `409` | LLM provider has not been verified (`LLM_NOT_VERIFIED`) |
| `409` | A configured Ollama model is not pulled (`EXTRACTION_MODEL_MISSING`); `details.missing_models` lists them |

---

## Source CRUD

### List Sources

```
GET /api/v1/sources
```

Paginated list of sources with optional filters. Returns
[PaginatedSourcesResponse](#paginatedsourcesresponse) containing
[SourceSummaryResponse](#sourcesummaryresponse) items.

```bash
curl "http://localhost/api/v1/sources?status=committed"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default (50) | Items per page (capped at `max_page_size`) |
| `source_type` | string | No | `null` | Filter by source type (`pdf`, `text`, `csv`, `webpage`, etc.) |
| `status` | string | No | `null` | Filter by processing status (`pending`, `indexing`, `vision_pending`, `indexed`, `awaiting_confirmation`, `extracting`, `mcp_extracting`, `extracted`, `committing`, `committed`, `error`) |
| `enabled` | string | No | `null` | Filter by enabled state: `enabled` or `disabled` |
| `search` | string | No | `null` | Search in title, filename and origin URL |
| `tag_id` | string | No | `null` | Filter by tag ID |
| `tags` | string[] | No | `[]` | Only sources carrying these tags, by name (repeat the parameter: `?tags=research&tags=q3`). A tag the rule refuses is a `400` with its message; a tag no source carries returns an empty page. The filter runs before paging, so `pagination.total` counts only the matches. |
| `match` | string | No | `any` | `any`: sources carrying any of `tags`; `all`: carrying every one. Another value is a `422`. |
| `in_site` | bool | No | `null` | Pages of imported sites only (`true`) or none of them (`false`); one site's pages: [`GET /sources/sites/{site_id}/pages`](#list-site-pages) |

**Response** `200 OK` -- [PaginatedSourcesResponse](#paginatedsourcesresponse)

```json
{
  "data": [
    {
      "id": "src_abc123",
      "filename": "research-paper.pdf",
      "file_type": "pdf",
      "file_size": 204800,
      "title": "A Research Paper",
      "site_id": null,
      "site_gone_at": null,
      "site_left_out": false,
      "status": "committed",
      "chunk_count": 42,
      "extraction_entities_count": 85,
      "extraction_relationships_count": 120,
      "domain_version": "1.9.0",
      "domain_changed_since_extraction": false,
      "cached_quality_grade": 82.5,
      "cached_quality_label": "Excellent",
      "summary": "A survey of graph-based retrieval methods.",
      "tags": [
        { "id": "tag_001", "name": "research", "color": "#4dabf5" }
      ],
      "created_at": "2026-03-09T10:00:00"
    }
  ],
  "pagination": {
    "total": 1,
    "page": 1,
    "page_size": 20,
    "total_pages": 1,
    "has_next": false,
    "has_prev": false
  }
}
```

Each item is a [SourceSummaryResponse](#sourcesummaryresponse) with additional fields including embedding info, LLM metrics, duration timings, and quality scores.

---

### Get Source

```
GET /api/v1/sources/{source_id}
```

Returns the full source detail including all lifecycle fields, LLM metrics, and
user metadata.

```bash
curl http://localhost/api/v1/sources/src_abc123
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK` -- [SourceResponse](#sourceresponse)

See the [Upload Single File](#upload-single-file) section for a full response example.

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Update Source

```
PATCH /api/v1/sources/{source_id}
```

Update mutable source fields.

```bash
curl -X PATCH http://localhost/api/v1/sources/src_abc123 \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Updated Title",
    "enabled": true,
    "user_metadata": { "category": "research" }
  }'
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `title` | string | No | New display title |
| `processing_status` | string | No | Override the lifecycle status; must be a `SourceStatus` value (`pending`, `indexing`, `vision_pending`, `indexed`, `awaiting_confirmation`, `extracting`, `mcp_extracting`, `extracted`, `committing`, `committed`, `error`) -- an unknown value is rejected with `422` |
| `enabled` | bool | No | Enable or disable the source |
| `user_metadata` | object | No | Arbitrary key-value metadata |
| `summary` | string | No | The one-line summary (folded to one line); `""` clears it, and leaving it out keeps it. Longer than `source_processing.summary_max_chars` is a `400`, and nothing is changed. |

**Response** `200 OK` -- [SourceResponse](#sourceresponse)

| Status | Description |
|--------|-------------|
| `400` | Summary too long |
| `404` | Source not found |

---

### Delete Source

```
DELETE /api/v1/sources/{source_id}
```

Permanently deletes the source, its chunks, citations and search index entries, and
releases its part of the knowledge graph: the source's memberships, the nodes and edges
no other source attests, and the templates it created that nothing left in the graph
uses. A node or edge another source also attests stays and is rebuilt from the sources
that remain, a template still in use passes to a source that uses it, and person-made
nodes stay.

Its files go too: the upload and the page images made from it. A file the source only
reads in place (`/data/mcp`) stays.

Versions up to 0.8.0 also kept a copy of the source's text in the data folder
(`sources/<source_id>/original.txt`), and left it there when the source was deleted. The
copy is now deleted with its source. If you copied a database folder by hand, it stays
until the source is deleted in both databases. To remove the copies of sources that are
already gone, delete the folders in the data folder's `sources/` whose id no longer
exists in any of your databases.

```bash
curl -X DELETE http://localhost/api/v1/sources/src_abc123
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `204 No Content`

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

## Docs Sites

Import every page of a docs site, each page as its own source, and
check the site for updates later. See the [Site import user guide](../../user-guide/site-import.md)
for how pages are found and what a refresh changes.

### Preview Site

```
POST /api/v1/sources/sites/previews
```

Discover the pages of the site at an address. Nothing is imported. The address
passes the strict SSRF check first. Discovery runs on the preview's budget (the
`web.site_preview_*` settings), so the answer comes in seconds; past it, the
answer is what was found, with `capped` set.

```bash
curl -X POST http://localhost/api/v1/sources/sites/previews \
  -H "Content-Type: application/json" \
  -d '{"url": "https://docs.example.com"}'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `url` | string | **Yes** | -- | Site address (must start with `http://` or `https://`) |

**Response** `200 OK` -- `SitePreviewResponse`

| Field | Type | Description |
|-------|------|-------------|
| `url` | string | The site's address |
| `title` | string | The site's title |
| `method` | string | How the pages were found: `llms_txt`, `sitemap`, `crawl`, or `none` (no pages found) |
| `page_count` | int | Number of pages found |
| `pages` | object[] | The pages, each `{url, title}` (`title` is `""` when the method does not know it) |
| `capped` | bool | The site has more pages than `web.site_max_pages` (or the preview's budget ran out) |

```json
{
  "url": "https://docs.example.com/",
  "title": "Example Docs",
  "method": "llms_txt",
  "page_count": 71,
  "pages": [
    { "url": "https://docs.example.com/getting-started", "title": "Getting Started" }
  ],
  "capped": false
}
```

| Status | Description |
|--------|-------------|
| `400` | The address fails the SSRF check (loopback, private, link-local, or cloud metadata address) |

---

### Import Site

```
POST /api/v1/sources/sites
```

Create the site and enqueue its import. Every page the import's own discovery
finds is imported, except the `exclude`d ones, so a capped preview never drops
the rest of the site. Returns at once with the site (status `queued`); poll
[Get Site](#get-site) for its progress.

```bash
curl -X POST http://localhost/api/v1/sources/sites \
  -H "Content-Type: application/json" \
  -d '{"url": "https://docs.example.com", "options": {"analysis_depth": "quick"}}'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `url` | string | **Yes** | -- | Site address (must start with `http://` or `https://`) |
| `exclude` | string[] | No | `null` | Page addresses (from the preview) to leave out; at most `web.site_max_pages` entries. The site remembers them (`excluded_pages`): every refresh keeps them out |
| `options` | object | No | `{}` | The [Import from URL](#import-from-url) options (every parameter but `url`), applied to every page. Two site rules override them: no page waits for domain confirmation (`auto_confirm` is always on) and `skip_duplicates` never applies. |

**Response** `202 Accepted` -- [SiteResponse](#siteresponse)

```json
{
  "id": "6f1c2a9e-4b7d-4e21-9c55-0a8d3e7b1f42",
  "url": "https://docs.example.com",
  "title": "https://docs.example.com",
  "discovery_method": null,
  "status": "queued",
  "run_in_progress": true,
  "page_count": 0,
  "options": { "extraction_depth": "quick", "auto_confirm": true, "skip_duplicates": false },
  "error_message": null,
  "created_at": "2026-10-22T10:00:00",
  "last_checked_at": null,
  "progress": {
    "total": 0, "done": 0, "failed": 0, "awaiting_confirmation": 0,
    "in_progress": 0, "gone": 0, "by_status": {}
  },
  "excluded_pages": []
}
```

The site's `title` is its address until the import's discovery names it.
`options` holds the stored upload options of every page (abridged above).

| Status | Description |
|--------|-------------|
| `400` | The address fails the SSRF check, or `exclude` has more than `web.site_max_pages` entries or an entry that names no page of the site — no scheme, a bare path, another host, or outside the site's path (`VALIDATION_ERROR`, field `exclude`) |
| `409` | The site (the same address scope) is already imported in this database (`CONFLICT`); `details.site` is that site as a [SiteResponse](#siteresponse). Refresh it instead. |
| `409` | LLM provider has not been verified (`LLM_NOT_VERIFIED`) |
| `409` | A configured Ollama model is not pulled (`EXTRACTION_MODEL_MISSING`); `details.missing_models` lists them |

---

### List Sites

```
GET /api/v1/sources/sites
```

The imported sites, newest first, each with its progress.

```bash
curl "http://localhost/api/v1/sources/sites?page=1&page_size=20"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default (50) | Items per page (capped at `max_page_size`) |

**Response** `200 OK` -- `PaginatedSitesResponse`

```json
{
  "data": [
    {
      "id": "6f1c2a9e-4b7d-4e21-9c55-0a8d3e7b1f42",
      "url": "https://docs.example.com",
      "title": "Example Docs",
      "discovery_method": "llms_txt",
      "status": "imported",
      "run_in_progress": false,
      "page_count": 71,
      "options": { "extraction_depth": "quick", "auto_confirm": true, "skip_duplicates": false },
      "error_message": null,
      "created_at": "2026-10-22T10:00:00",
      "last_checked_at": "2026-10-22T10:20:00",
      "progress": {
        "total": 71, "done": 69, "failed": 2, "awaiting_confirmation": 0,
        "in_progress": 0, "gone": 0, "by_status": { "committed": 69, "error": 2 }
      },
      "excluded_pages": ["https://docs.example.com/changelog"]
    }
  ],
  "pagination": {
    "total": 1,
    "page": 1,
    "page_size": 20,
    "total_pages": 1,
    "has_next": false,
    "has_prev": false
  }
}
```

Each item is a [SiteResponse](#siteresponse).

---

### Get Site

```
GET /api/v1/sources/sites/{site_id}
```

One site with its progress, computed from its pages counted by status.

```bash
curl http://localhost/api/v1/sources/sites/6f1c2a9e-4b7d-4e21-9c55-0a8d3e7b1f42
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `site_id` | string (path) | **Yes** | Site ID |

**Response** `200 OK` -- [SiteResponse](#siteresponse)

See the [List Sites](#list-sites) response for an example item.

| Status | Description |
|--------|-------------|
| `404` | Site not found |

---

### List Site Pages

```
GET /api/v1/sources/sites/{site_id}/pages
```

The site's pages, newest first, as the sources list shows them, gone pages
included. A page a refresh no longer found on the site has `site_gone_at` set;
it is kept until you delete it.

```bash
curl "http://localhost/api/v1/sources/sites/6f1c2a9e-4b7d-4e21-9c55-0a8d3e7b1f42/pages?page=1&page_size=20"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `site_id` | string (path) | **Yes** | -- | Site ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default (50) | Items per page (capped at `max_page_size`) |

**Response** `200 OK` -- [PaginatedSourcesResponse](#paginatedsourcesresponse)

Each item is a [SourceSummaryResponse](#sourcesummaryresponse) with its
`origin_url` and `site_id`; see the [List Sources](#list-sources) response
for the shape.

| Status | Description |
|--------|-------------|
| `404` | Site not found |

---

### Refresh Site

```
POST /api/v1/sources/sites/{site_id}/refreshes
```

Check a site for updates. Discovery runs again and every page is fetched: an
unchanged page is left alone, a changed one is re-imported in place, a new one
is added, and one the site no longer lists is marked gone (`progress.gone`,
the page's `site_gone_at`), never deleted. The pages the site leaves out
(`excluded_pages`) stay out and are not checked; a body with `exclude` replaces
that list from now on, and `[]` brings every page back. A run whose worker was
killed goes stale after the operations timeout and does not block a refresh;
the refresh resumes it.

```bash
curl -X POST http://localhost/api/v1/sources/sites/6f1c2a9e-4b7d-4e21-9c55-0a8d3e7b1f42/refreshes
# or, replacing the pages the site leaves out:
curl -X POST http://localhost/api/v1/sources/sites/6f1c2a9e-4b7d-4e21-9c55-0a8d3e7b1f42/refreshes \
  -H "Content-Type: application/json" \
  -d '{"exclude": ["https://docs.example.com/changelog"]}'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `site_id` | string (path) | **Yes** | -- | Site ID |
| `exclude` | string[] (body) | No | omitted | A new list of page addresses to leave out, replacing the site's; omitted (or no body) keeps the current list, `[]` brings every page back; at most `web.site_max_pages` entries |

**Response** `202 Accepted` -- [SiteResponse](#siteresponse) (status `queued`)

| Status | Description |
|--------|-------------|
| `400` | `exclude` has more than `web.site_max_pages` entries, or an entry that names no page of the site (`VALIDATION_ERROR`, field `exclude`) |
| `404` | Site not found |
| `409` | A live run of the site is queued or under way (`CONFLICT`; `details` carries `site_id` and `status`) |
| `409` | LLM provider has not been verified (`LLM_NOT_VERIFIED`) |
| `409` | A configured Ollama model is not pulled (`EXTRACTION_MODEL_MISSING`); `details.missing_models` lists them |

---

### Delete Site

```
DELETE /api/v1/sources/sites/{site_id}
```

Delete a site. Its pages stay as ordinary sources unless `delete_pages` is
`true`, which deletes each page through the source delete
([Delete Source](#delete-source)) first.

```bash
curl -X DELETE "http://localhost/api/v1/sources/sites/6f1c2a9e-4b7d-4e21-9c55-0a8d3e7b1f42?delete_pages=true"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `site_id` | string (path) | **Yes** | -- | Site ID |
| `delete_pages` | bool (query) | No | `false` | Also delete the site's pages |

**Response** `204 No Content`

| Status | Description |
|--------|-------------|
| `404` | Site not found |
| `409` | A live run of the site is queued or under way (`CONFLICT`; `details` carries `site_id` and `status`); wait for it, or for it to go stale |

---

## Source Metadata

### List Extraction Domains

```
GET /api/v1/sources/domains
```

Returns available extraction domains for selection. Includes built-in domains
and any per-database custom domains. Each carries its `role`: `floor` for the
floor every source extracts with (`generic`), `pack` for a pack a source may
add. Requests name packs only (`packs`); the floor is implied.

`prompt_tokens` is about how many prompt tokens a domain costs before any text:
for the floor the whole prompt of a source without packs, for a pack what it
adds. A source costs the floor plus its packs.

```bash
curl http://localhost/api/v1/sources/domains
```

**Response** `200 OK`

```json
{
  "domains": [
    {
      "name": "generic",
      "description": "General-purpose entity extraction",
      "icon": null,
      "version": "1.0",
      "builtin": true,
      "has_examples": false,
      "extraction_density": 1.0,
      "prompt_tokens": 1667,
      "role": "floor",
      "warnings": []
    },
    {
      "name": "technical",
      "description": "Technical documentation and specifications",
      "icon": "Memory",
      "version": "1.0",
      "builtin": true,
      "has_examples": true,
      "extraction_density": 1.4,
      "prompt_tokens": 639,
      "role": "pack",
      "warnings": []
    }
  ]
}
```

`warnings` names what a pack's file sets that is ignored, such as an `extraction_limits` key that is no setting. A pack whose file was refused is not listed; `chaoscypher doctor` says why.

---

### List Upload Formats

```
GET /api/v1/sources/formats
```

The file extensions an upload gets through with: a loader reads them, a
plugin's included, and `batching.upload_content_type_allowlist` lets them in.

```bash
curl http://localhost/api/v1/sources/formats
```

**Response** `200 OK`

```json
{
  "extensions": [".csv", ".docx", ".epub", ".pdf", ".txt"]
}
```

---

### Get Processing Stats

```
GET /api/v1/sources/stats
```

Aggregate processing statistics across all sources.

```bash
curl http://localhost/api/v1/sources/stats
```

**Response** `200 OK`

```json
{
  "total_files": 25,
  "by_status": {
    "committed": 20,
    "indexed": 3,
    "error": 2
  },
  "total_size_bytes": 104857600
}
```

| Field | Type | Description |
|-------|------|-------------|
| `total_files` | int | Total number of sources in the database |
| `by_status` | object | Count of sources grouped by lifecycle status |
| `total_size_bytes` | int | Sum of `file_size` across all sources, in bytes |

---

## Extraction Management

### Trigger Extraction

```
POST /api/v1/sources/{source_id}/extraction
```

Trigger manual entity extraction for a source. The source must be in `indexed`
status, or `committed` with `force`. Returns `202 Accepted` while extraction runs in the background.

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/extraction \
  -H "Content-Type: application/json" \
  -d '{
    "analysis_depth": "full",
    "domain": "technical",
    "force": false
  }'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `analysis_depth` | string | No | `full` | Extraction depth: `full` or `quick` |
| `packs` | string[] | No | `null` | Force the packs (`[]` is the floor alone). Detected if omitted (with no `domain`). |
| `domain` | string | No | `null` | One pack, the single-element form of `packs`. |
| `filtering_mode` | string | No | persisted | Override the source's persisted `filtering_mode` **for this run only**. |
| `force` | bool | No | `false` | Extract a `committed` source again. Its part of the graph is removed first. |
| `content_filtering` | bool | No | `true` | Accepted, but the setting stored with the source at upload is the one used. |
| `enable_direction_correction` | bool | No | `null` | Swap (`true`) or drop (`false`) misdirected relationships. `null` = domain / global default. |
| `protect_orphans` | bool | No | `null` | Keep (`true`) or drop (`false`) the orphan entities that carry no description or evidence; an orphan that carries either is always kept, flagged. `null` = domain / global default. |
| `enable_inverse_relationships` | bool | No | `null` | When `false`, inverse edges are not created during commit. `null` = global default (`true`). |
| `max_entity_degree_override` | int | No | `null` | Hard cap on relationships per entity for this source. `null` = domain / global default. |

`filtering_mode` and content filtering come from the source's upload settings when the call does not name them. `analysis_depth` does not: it is `full` unless you pass `quick`.

:::info Per-call overrides are not persisted

An explicit `filtering_mode` applies to **this extraction run only** — the
source row is not modified, so the next run without an override goes back to
the persisted value. Omit the field to use the persisted mode.

Fixed 2026-08-04: this override previously had no effect. The worker resolved
filtering mode from the source row before the request payload, and since the
column is non-nullable with `default="balanced"` the row value was never empty
— so the payload branch was unreachable for every real source and callers paid
for a full re-extraction under the old mode. The cascade now prefers an
explicit per-call value.

:::

**Response** `202 Accepted`

```json
{
  "source_id": "src_abc123",
  "status": "extracting"
}
```

When the domain-confirmation gate parks the source instead of starting
extraction, the response is `{"source_id": "src_abc123", "status":
"awaiting_confirmation"}` — confirm via
[Confirm Domain (Extraction Gate)](#confirm-domain-extraction-gate) to proceed.

| Status | Description |
|--------|-------------|
| `400` | The source is not `indexed` (with `force`: `indexed` or `committed`), for example because an extraction is already running; or both `packs` and `domain` were given |
| `404` | Source not found |
| `503` | No LLM provider is configured. The source and its graph are left as they were. |

---

### Get Extraction Progress

```
GET /api/v1/sources/{source_id}/extraction
```

Returns detailed extraction progress including job status, chunk-level counts,
and the chunk being read now.

```bash
curl http://localhost/api/v1/sources/src_abc123/extraction
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK`

```json
{
  "source_id": "src_abc123",
  "job_id": "job_xyz789",
  "status": "running",
  "has_extraction_job": true,
  "total_chunks": 10,
  "completed_chunks": 6,
  "failed_chunks": 0,
  "progress_percent": 60.0,
  "chunks_by_status": {
    "completed": 6,
    "running": 1,
    "queued": 3
  },
  "total_entities": 52,
  "total_relationships": 78,
  "extraction_depth": "full",
  "started_at": "2026-03-09T10:00:00",
  "completed_at": null,
  "current_chunk": {
    "chunk_index": 6,
    "retry_count": 0,
    "max_retries": 3,
    "started_at": "2026-03-09T10:02:30",
    "elapsed_seconds": 12.4
  }
}
```

When no extraction job exists:

```json
{
  "source_id": "src_abc123",
  "status": "indexed",
  "has_extraction_job": false,
  "message": "No active extraction job for this source"
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Cancel Extraction

```
DELETE /api/v1/sources/{source_id}/extraction
```

Cancels all pending and queued extraction chunks. Already running or completed
chunks are not affected. Source status reverts to `indexed` (RAG search still
works).

```bash
curl -X DELETE http://localhost/api/v1/sources/src_abc123/extraction
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `204 No Content`

| Status | Description |
|--------|-------------|
| `404` | Source not found or no active extraction job |

---

### Confirm Domain (Extraction Gate)

Sources can pause in the `awaiting_confirmation` state so you can confirm (or
correct) the auto-detected extraction domain before the long extraction pass
runs. These two endpoints release parked sources for extraction.

#### Confirm Single Source

```
POST /api/v1/sources/{source_id}/confirmation
```

Confirm a single parked source's detected domain and any extraction option
overrides, then release it for extraction. All body fields are optional and
mirror the editable options of [Trigger Extraction](#trigger-extraction).

The endpoint is **state-aware**: a parked (`awaiting_confirmation`) source
CAS-flips to `indexed` and re-queues the extraction path; a pre-gate source
(`pending`, `indexing`, `vision_pending`, or `indexed` but not yet confirmed)
records the decision without re-queueing, and the analysis stage proceeds on its
own.

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/confirmation \
  -H "Content-Type: application/json" \
  -d '{"domain": "technical"}'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `analysis_depth` | string | No | `full` | Extraction depth: `full` or `quick` |
| `packs` | string[] | No | `null` | The confirmed packs (`[]` is the floor alone). Defaults to the proposed packs if omitted (with no `domain`). |
| `domain` | string | No | `null` | One pack, the single-element form of `packs`. |
| `filtering_mode` | string | No | persisted | Override the persisted `filtering_mode` for this run. |
| `content_filtering` | bool | No | `null` | Tri-state: `null` leaves the persisted value as-is; `true`/`false` overrides it. |
| `enable_direction_correction` | bool | No | `null` | Override relationship direction correction. |
| `protect_orphans` | bool | No | `null` | Override orphan-entity protection (whether the orphans carrying no description or evidence are kept). |
| `enable_inverse_relationships` | bool | No | `null` | Override inverse-relationship generation. |
| `max_entity_degree_override` | int | No | `null` | Per-source entity degree cap (must be `> 0`). |

**Response** `202 Accepted`

```json
{
  "source_id": "src_abc123",
  "status": "indexed"
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |
| `409` | Source is past the extraction gate, already confirmed, or errored |

#### Bulk Confirm Sources

```
POST /api/v1/sources/confirmation
```

Confirm many parked sources in a single call. Each source is confirmed
independently with its detected domain and proposal options (no per-item
overrides — use the single endpoint to override). A per-item failure does not
abort the batch.

```bash
curl -X POST http://localhost/api/v1/sources/confirmation \
  -H "Content-Type: application/json" \
  -d '{"source_ids": ["src_abc123", "src_def456"]}'
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_ids` | string[] | **Yes** | IDs of the parked sources to confirm |

**Response** `202 Accepted`

```json
{
  "confirmed": 1,
  "failed": 1,
  "results": [
    { "source_id": "src_abc123", "ok": true, "error": null },
    { "source_id": "src_def456", "ok": false, "error": "Source is past the extraction gate" }
  ]
}
```

---

### Reclassify Source Domain

```
POST /api/v1/sources/{source_id}/reclassify
```

Change the extraction domain for a source and queue a new extraction pass.
Returns `202 Accepted` while the new extraction runs in the background.

For sources that are already `committed`, this endpoint atomically releases the
source's part of the graph (as [Delete Source](#delete-source) does) before
dispatching so the new extraction starts clean.

**When to use:** When auto-detection chose the wrong domain, or when you want to
re-run extraction under a different domain template after reviewing the initial
results. Prefer this over setting `domain` at upload time — reclassify decouples
domain selection from the upload flow.

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/reclassify \
  -H "Content-Type: application/json" \
  -d '{"domain": "medical"}'
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `packs` | string[] | One of the two | The packs to use (e.g. `["historical", "literary"]`; `[]` is the floor alone). See [`GET /sources/domains`](#list-extraction-domains). |
| `domain` | string | One of the two | One pack (e.g. `medical`), the single-element form of `packs`. |

**Response** `202 Accepted`

```json
{
  "source_id": "src_abc123",
  "status": "extracting"
}
```

| Status | Description |
|--------|-------------|
| `400` | Source is not in a reclassifiable state (`indexed` or `committed` required) |
| `404` | Source not found |
| `503` | No LLM provider configured |

---

### List Extraction Tasks

```
GET /api/v1/sources/{source_id}/extraction/tasks
```

Paginated list of individual chunk extraction tasks (LLM processing groups).
Useful for debugging and analytics.

```bash
curl "http://localhost/api/v1/sources/src_abc123/extraction/tasks?page=1&page_size=20"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default | Items per page |
| `include_content` | bool | No | `false` | Include full `input_text` and `llm_response_json` (large payloads) |

**Response** `200 OK` -- [ExtractionTaskListResponse](#extractiontasklistresponse)

```json
{
  "tasks": [
    {
      "id": "task_001",
      "job_id": "job_xyz789",
      "chunk_index": 0,
      "hierarchical_group_id": "group_a",
      "small_chunk_ids": ["chunk_001", "chunk_002"],
      "status": "completed",
      "created_at": "2026-03-09T10:00:00",
      "queued_at": "2026-03-09T10:00:01",
      "started_at": "2026-03-09T10:00:05",
      "completed_at": "2026-03-09T10:00:09",
      "llm_duration_ms": 3800,
      "retry_count": 0,
      "entity_count": 8,
      "relationship_count": 12,
      "invalid_relationship_count": 1,
      "small_chunk_numbers": [1, 2],
      "input_text_length": 3200,
      "llm_response_length": 1800,
      "input_tokens": 1100,
      "output_tokens": 620,
      "context_window_available": 128000,
      "input_text": null,
      "llm_response_json": null,
      "filtering_log": null,
      "error_message": null,
      "error_type": null
    }
  ],
  "total": 10,
  "page": 1,
  "page_size": 20
}
```

:::note[Content fields]

Set `include_content=true` to populate `input_text` and `llm_response_json`.
By default only their lengths are returned for performance.

:::

---

### Get Extraction Task

```
GET /api/v1/sources/{source_id}/extraction/tasks/{task_id}
```

Returns a single extraction task with full details, including content fields.

```bash
curl http://localhost/api/v1/sources/src_abc123/extraction/tasks/task_001
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `task_id` | string (path) | **Yes** | Extraction task ID |

**Response** `200 OK` -- [ExtractionTaskResponse](#extractiontaskresponse)

Same shape as items in the task list, but with `input_text`, `llm_response_json`,
and `filtering_log` fully populated.

| Status | Description |
|--------|-------------|
| `404` | Extraction task not found |

---

### Get Extraction Task Stats

```
GET /api/v1/sources/{source_id}/extraction/stats
```

Aggregate statistics (min/avg/max) for extraction tasks, computed via SQL
aggregates without loading every row.

```bash
curl http://localhost/api/v1/sources/src_abc123/extraction/stats
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK` -- [ExtractionTaskStatsResponse](#extractiontaskstatsresponse)

```json
{
  "total_tasks": 10,
  "context_window": 128000,
  "min_input_tokens": 800,
  "max_input_tokens": 2400,
  "avg_input_tokens": 1500,
  "min_output_tokens": 300,
  "max_output_tokens": 900,
  "avg_output_tokens": 600,
  "min_total_tokens": 1100,
  "max_total_tokens": 3300,
  "avg_total_tokens": 2100,
  "min_utilization": 0.86,
  "max_utilization": 2.58,
  "avg_utilization": 1.64,
  "min_duration_ms": 2100,
  "max_duration_ms": 6800,
  "avg_duration_ms": 4200,
  "total_entities": 85,
  "avg_entities_per_task": 8.5,
  "total_relationships": 120,
  "avg_relationships_per_task": 12.0,
  "total_retries": 2,
  "max_retries_single_task": 1,
  "total_invalid_relationships": 5,
  "avg_invalid_per_task": 0.5,
  "total_entities_filtered": 3,
  "total_relationships_filtered": 7,
  "filtering_stage_summary": [
    { "stage": "exact_dedup", "total_removed": 2, "chunk_count": 2 },
    { "stage": "relationship_dedup", "total_removed": 5, "chunk_count": 3 }
  ],
  "system_prompt": "You are an entity extraction assistant...",
  "extraction_rules_template": "...",
  "entity_templates": "...",
  "relationship_templates": "...",
  "domain_guidance": "...",
  "domain_examples": "..."
}
```

| Status | Description |
|--------|-------------|
| `404` | No extraction statistics available for this source |

---

### Get Extraction Chart Data

```
GET /api/v1/sources/{source_id}/extraction/charts
```

Returns all extraction tasks with minimal fields for UI chart rendering.
No pagination -- returns all tasks at once for efficient charting.

```bash
curl http://localhost/api/v1/sources/src_abc123/extraction/charts
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK`

```json
[
  {
    "id": "task_chunk_001",
    "chunk_index": 0,
    "status": "completed",
    "retry_count": 0,
    "entity_count": 8,
    "relationship_count": 12,
    "invalid_relationship_count": 0,
    "input_text_length": 3200,
    "llm_duration_ms": 3800
  },
  {
    "id": "task_chunk_002",
    "chunk_index": 1,
    "status": "completed",
    "retry_count": 1,
    "entity_count": 6,
    "relationship_count": 9,
    "invalid_relationship_count": 1,
    "input_text_length": 2800,
    "llm_duration_ms": 5200
  }
]
```

---

### Get Cross-Chunk Filtering Log

```
GET /api/v1/sources/{source_id}/extraction/filteringlog
```

Returns the cross-chunk deduplication filtering log from the post-extraction
merging stage. Shows entities and relationships removed during structural
filtering, exact/semantic deduplication, and relationship deduplication.

```bash
curl http://localhost/api/v1/sources/src_abc123/extraction/filteringlog
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK`

```json
{
  "stages": [
    {
      "stage": "exact_dedup",
      "removed_count": 3,
      "details": ["Entity 'Python' duplicate removed", "..."]
    }
  ],
  "total_removed": 5
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found or no filtering log available |

---

### Retry Errored Source

```
POST /api/v1/sources/{source_id}/retry
```

Manually retry a source that is in `error` status. The retry target is determined
by `error_stage` on the source record — the service routes the source back to the
appropriate pipeline stage (indexing, extraction, or commit).

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/retry
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK` -- [SourceResponse](#sourceresponse)

Returns the updated source record after the retry has been queued.

| Status | Description |
|--------|-------------|
| `404` | Source not found |
| `409` | Source is not in `error` status or `error_stage` is unknown |

---

### Re-extract Source

```
POST /api/v1/sources/{source_id}/re_extract
```

Manually re-run entity extraction on a source (distinct from `retry`). The key difference:

- **Retry** preserves the cached extraction payload and re-runs only the failed stage
  (cheap — no additional LLM tokens for commit-only retries).
- **Re-extract** discards the cached payload and any previous extraction results,
  resets the source to `indexed`, and re-runs the full LLM extraction (expensive —
  costs LLM tokens).

Use this when you want to re-analyze a document after changing the extraction domain,
fixing domain-specific rules, or correcting the initial extraction output.

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/re_extract
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `202 Accepted` -- [SourceResponse](#sourceresponse)

Returns the updated source record after the re-extraction job has been queued.

**Allowed source states:**

- `committed` — Atomically releases the source's part of the graph (as
  [Delete Source](#delete-source) does), resets to `indexed`, and re-extracts.
- `error` (after post-INDEXING stage) — Resets to `indexed`, clears cached payload,
  and re-extracts.
- `indexed` / `extracted` / `extracting` / `mcp_extracting` / `committing` — Forcibly
  resets to `indexed`, clears payload, and re-extracts.

**Rejected source states:**

- `pending` / `indexing` — Returns `400`; the source has not yet produced extraction
  artifacts. Wait for indexing to complete, then retry.

:::info[Persisted settings carry over]

Re-extract reuses the source's persisted upload settings (`auto_analyze`, `enable_normalization`, `enable_vision`, `content_filtering`, `filtering_mode`) — what you uploaded with is what you re-extract with.

**Optional body.** Send any subset of those five fields to override them **for
this run only**; the source row is not modified. Omitted fields fall through to
the persisted values, so sending no body behaves exactly as before:

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/re_extract \
  -H "Content-Type: application/json" \
  -d '{"filtering_mode": "strict"}'
```

Fixed 2026-08-04: the handler previously declared no body model, so FastAPI
discarded any JSON silently and returned `202` for a full, token-costing
re-extraction under the *old* settings, with nothing signalling that the
override had been dropped.

`force_re_extract` also resets every quality counter on the source row back to zero and clears `vector_indexing_status` to `pending`, so the new run starts with a clean counter set.

:::

| Status | Description |
|--------|-------------|
| `404` | Source not found |
| `400` | Source is in `pending` or `indexing` state (not yet indexable) |
| `409` | Source or system processing is paused |
| `503` | No LLM provider is configured |

---

### List Source Recovery Events

```
GET /api/v1/sources/{source_id}/recovery_events
```

Returns the recovery audit trail for a source — every automatic recovery attempt, what was dispatched, and when. Backs the source detail page's recovery panel so operators can diagnose repeated failures without grepping container logs. Events are returned newest first.

```bash
curl "http://localhost/api/v1/sources/src_abc123/recovery_events?page=1&page_size=20"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default (50) | Items per page (capped at `max_page_size`) |

:::caution Changed in v0.4.0

This endpoint previously used a `?limit=` cap (1--200) and returned
`{"events": [...]}`. It now uses the standard `?page=&page_size=` pagination
model and the house `{data, pagination}` envelope, matching every other list
endpoint. **`?limit=` is no longer read, and the `events` key is gone** — update
external API consumers accordingly. The web UI ships already migrated.

:::

**Response** `200 OK`

```json
{
  "data": [
    {
      "id": "rev_001",
      "source_id": "src_abc123",
      "database_name": "default",
      "attempt_at": "2026-03-09T10:05:00",
      "from_status": "extracting",
      "action_taken": "extract_chunk",
      "reason": "stalled",
      "enqueued_count": 1
    }
  ],
  "pagination": {
    "total": 1,
    "page": 1,
    "page_size": 20,
    "total_pages": 1,
    "has_next": false,
    "has_prev": false
  }
}
```

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Event row identifier |
| `source_id` | string | Source whose recovery this event records |
| `database_name` | string | Database scope |
| `attempt_at` | datetime | When the recovery dispatch fired |
| `from_status` | string | Source status when the recovery classifier fired |
| `action_taken` | string | Operation dispatched: `extract_chunk`, `import_commit`, `index_document`, `import_analysis`, `finalize_extraction`, `compound` (multi-task dispatch), or `mark_failed` (terminal, nothing enqueued) |
| `reason` | string | Why the classifier fired: `stalled`, `compound`, or the failure cause for `mark_failed` (e.g. `abandoned`) |
| `enqueued_count` | int | Queue tasks enqueued by this dispatch (1 for single-task actions, more for compound, 0 for `mark_failed`) |

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Cleanup Orphan Chunk Tasks

```
POST /api/v1/sources/cleanup/orphan_tasks
```

Triggers an immediate sweep of orphaned chunk tasks — tasks whose parent
extraction job completed or failed but whose rows were not updated. Normally
run automatically on a schedule; use this endpoint to trigger it on demand
after bulk operations or during recovery.

```bash
curl -X POST http://localhost/api/v1/sources/cleanup/orphan_tasks
```

**Response** `200 OK`

```json
{
  "deleted_count": 12,
  "retention_days": 7
}
```

| Field | Type | Description |
|-------|------|-------------|
| `deleted_count` | int | Number of orphaned task rows removed |
| `retention_days` | int | Configured orphan retention window (from `SourceRecoverySettings`) |

---

### Abort All Processing

```
DELETE /api/v1/sources/{source_id}/processing
```

Cancels all queued/running tasks (indexing or extraction) and resets the source
status appropriately.

```bash
curl -X DELETE http://localhost/api/v1/sources/src_abc123/processing
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `204 No Content`

| Status | Description |
|--------|-------------|
| `400` | Source is not in a processing state |
| `404` | Source not found |

:::info[Status after abort]

- `pending` / `indexing` -> `error` (with message "Processing/Indexing aborted by user")
- `extracting` -> `indexed` (RAG still usable)
- `committing` -> `extracted`

:::

---

## Chunks

### List Chunks

```
GET /api/v1/sources/{source_id}/chunks
```

Paginated list of document chunks for a source.

```bash
curl "http://localhost/api/v1/sources/src_abc123/chunks?page=1&page_size=20"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default | Items per page |
| `status` | string | No | `null` | Filter by chunk status |

**Response** `200 OK` -- [ChunkListResponse](#chunklistresponse)

```json
{
  "data": [
    {
      "id": "chunk_001",
      "source_id": "src_abc123",
      "chunk_index": 0,
      "content": "This is the first chunk of the document...",
      "page_number": 1,
      "start_time": null,
      "end_time": null,
      "section": "Introduction",
      "group_index": 0,
      "status": "indexed",
      "created_at": "2026-03-09T10:00:05"
    }
  ],
  "pagination": {
    "total": 42,
    "page": 1,
    "page_size": 20,
    "total_pages": 3,
    "has_next": true,
    "has_prev": false
  }
}
```

---

### Get Chunks Batch

```
GET /api/v1/sources/{source_id}/chunks/batch
```

Fetch multiple small chunks by ID in a single batch request. This is used by the UI to display the raw text of chunks related to an extraction task.

```bash
curl "http://localhost/api/v1/sources/src_abc123/chunks/batch?ids=chunk_001,chunk_002"
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `ids` | string (query) | **Yes** | Comma-separated list of chunk IDs |

**Response** `200 OK`

```json
{
  "chunks": [
    {
      "id": "chunk_001",
      "content": "This is chunk one content...",
      "chunk_index": 0
    },
    {
      "id": "chunk_002",
      "content": "This is chunk two content...",
      "chunk_index": 1
    }
  ]
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---



### Get Chunk

```
GET /api/v1/sources/{source_id}/chunks/{chunk_id}
```

Returns a single chunk by ID.

```bash
curl http://localhost/api/v1/sources/src_abc123/chunks/chunk_001
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `chunk_id` | string (path) | **Yes** | Chunk ID |

**Response** `200 OK` -- [ChunkResponse](#chunkresponse)

```json
{
  "id": "chunk_001",
  "source_id": "src_abc123",
  "chunk_index": 0,
  "content": "This is the first chunk of the document...",
  "page_number": 1,
  "start_time": null,
  "end_time": null,
  "section": "Introduction",
  "group_index": 0,
  "status": "indexed",
  "created_at": "2026-03-09T10:00:05"
}
```

| Status | Description |
|--------|-------------|
| `404` | Chunk not found or does not belong to this source |

---

### Rerun Chunk

```
POST /api/v1/sources/{source_id}/chunks/{chunk_index}/rerun
```

Re-run extraction for a single chunk. Resets the chunk's extraction task to
`pending`, snapshots the prior result into the attempt history, walks the
source status back to `extracting`, and re-enqueues the chunk. Existing
committed entities are preserved (first-write-wins). Returns `202 Accepted`
while the re-run proceeds in the background.

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/chunks/0/rerun
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `chunk_index` | int (path) | **Yes** | Zero-based chunk index |

**Response** `202 Accepted`

| Status | Description |
|--------|-------------|
| `404` | Source or chunk task not found |
| `409` | Chunk is not in a re-runnable state |

---

### List Chunk Attempts

```
GET /api/v1/sources/{source_id}/chunks/{chunk_index}/attempts
```

List the prior extraction attempts recorded for a chunk (each rerun snapshots
the previous result). Read-only.

```bash
curl http://localhost/api/v1/sources/src_abc123/chunks/0/attempts
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `chunk_index` | int (path) | **Yes** | Zero-based chunk index |

**Response** `200 OK` — `{"data": [...]}` envelope of attempt summaries (`ChunkAttemptSummary`).

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Attempt ID |
| `chunk_task_id` | string | Parent chunk task ID |
| `attempt_number` | int | 1-indexed rerun count for this chunk |
| `snapshotted_at` | datetime | When this attempt's result was snapshotted |
| `started_at` | datetime? | When the attempt's LLM call started |
| `completed_at` | datetime? | When the attempt finished |
| `entity_count` | int | Entities extracted by this attempt |
| `relationship_count` | int | Relationships extracted |
| `invalid_relationship_count` | int | Invalid relationships filtered out |
| `finish_reason` | string? | Normalized provider finish reason: `stop`, `length`, `content_filter`, `tool_calls`, `error`, `unknown`. |
| `aborted_by_loop` | bool? | `true` when the answer was stopped early because it repeated itself. |
| `llm_duration_ms` | int? | LLM call duration in ms |
| `input_tokens` | int? | Actual input token count from LLM API |
| `output_tokens` | int? | Actual output token count from LLM API |
| `input_text_length` | int? | Input text character count |
| `llm_response_length` | int? | LLM response character count |
| `error_message` | string? | Error message if the attempt failed |
| `error_type` | string? | Error classification |

| Status | Description |
|--------|-------------|
| `404` | Source or chunk not found |

---

### Get Chunk Attempt

```
GET /api/v1/sources/{source_id}/chunks/{chunk_index}/attempts/{attempt_id}
```

Fetch one prior attempt with its full extraction body. Read-only.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `chunk_index` | int (path) | **Yes** | Zero-based chunk index |
| `attempt_id` | string (path) | **Yes** | Attempt ID |

**Response** `200 OK` — the full attempt detail.

| Status | Description |
|--------|-------------|
| `404` | Source, chunk, or attempt not found |

---

## Citations

### List Citations

```
GET /api/v1/sources/{source_id}/citations
```

Paginated list of entity citations (attributions) for a source. Each citation
links an extracted entity back to the source chunk it was found in.

```bash
curl "http://localhost/api/v1/sources/src_abc123/citations?page=1&page_size=20"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default | Items per page |

**Response** `200 OK` -- [SourceCitationListResponse](#sourcecitationlistresponse)

```json
{
  "citations": [
    {
      "id": "cit_001",
      "entity_uri": "urn:chaoscypher:node:abc123",
      "entity_label": "Python",
      "entity_type": "Programming Language",
      "source_id": "src_abc123",
      "chunk_id": "chunk_001",
      "confidence": 0.95,
      "extraction_method": "llm",
      "context_snippet": "...Python is a versatile programming language...",
      "created_at": "2026-03-09T10:05:00"
    }
  ],
  "total": 85,
  "page": 1,
  "page_size": 20
}
```

---

## Source Data Access

### Get Source Stats

```
GET /api/v1/sources/{source_id}/stats
```

Returns computed statistics for a single source.

```bash
curl http://localhost/api/v1/sources/src_abc123/stats
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK`

```json
{
  "total_chunks": 42,
  "total_content_length": 52000,
  "committed_chunks": 40,
  "staged_chunks": 2,
  "rejected_chunks": 0,
  "total_citations": 85,
  "entity_count": 65,
  "relationship_count": 120,
  "entity_type_distribution": { "Person": 30, "Organization": 20, "Location": 15 },
  "relationship_type_distribution": { "worksFor": 40, "locatedIn": 25 },
  "top_entities": [
    { "label": "Ada Lovelace", "type": "Person", "count": 12 }
  ],
  "avg_confidence": 0.91
}
```

| Field | Type | Description |
|-------|------|-------------|
| `total_chunks` | int | Total document chunks for this source |
| `total_content_length` | int | Sum of chunk content lengths, in characters |
| `committed_chunks` | int | Chunks with status `committed` |
| `staged_chunks` | int | Chunks with status `staged` |
| `rejected_chunks` | int | Chunks with status `rejected` |
| `total_citations` | int | Total entity citations generated from this source |
| `entity_count` | int | Unique entities cited in this source |
| `relationship_count` | int | Total relationship citations from this source |
| `entity_type_distribution` | object | Citation count grouped by entity template/type |
| `relationship_type_distribution` | object | Relationship-citation count grouped by edge label |
| `top_entities` | object[] | Up to 10 most-cited entities (`label`, `type`, `count`) |
| `avg_confidence` | float | Average citation confidence (0.0–1.0), rounded to 2 decimals |

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Get Source Entities

```
GET /api/v1/sources/{source_id}/entities
```

Paginated list of entities extracted from the document. Each entity includes
a computed `quality_score` (0-100).

```bash
curl "http://localhost/api/v1/sources/src_abc123/entities?page=1&page_size=20&sort_by=quality&sort_order=desc"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default | Items per page |
| `sort_by` | string | No | `default` | Sort field: `default`, `quality`, `confidence`, `name`, `type` |
| `sort_order` | string | No | `desc` | Sort direction: `asc` or `desc` |

**Response** `200 OK`

```json
{
  "entities": [
    {
      "name": "Python",
      "type": "ProgrammingLanguage",
      "confidence": 0.95,
      "description": "A versatile programming language",
      "source_chunks": [0, 3, 7],
      "quality_score": 92.5
    }
  ],
  "pagination": {
    "page": 1,
    "page_size": 20,
    "total": 85,
    "total_pages": 5,
    "has_next": true,
    "has_prev": false
  }
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Get Source Relationships

```
GET /api/v1/sources/{source_id}/relationships
```

Paginated list of relationships extracted from the document. Each relationship
is enriched with human-readable `from` and `to` entity names.

```bash
curl "http://localhost/api/v1/sources/src_abc123/relationships?page=1&page_size=20"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default | Items per page |

**Response** `200 OK`

```json
{
  "relationships": [
    {
      "source": 0,
      "target": 5,
      "type": "USES",
      "confidence": 0.88,
      "from": "FastAPI",
      "to": "Python"
    }
  ],
  "pagination": {
    "page": 1,
    "page_size": 20,
    "total": 120,
    "total_pages": 6,
    "has_next": true,
    "has_prev": false
  }
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Get Source Templates

```
GET /api/v1/sources/{source_id}/templates
```

Paginated list of graph templates created from extraction of this source.

```bash
curl "http://localhost/api/v1/sources/src_abc123/templates?page=1&page_size=20&template_type=node"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `template_type` | string | No | `null` | Filter by type: `node` or `edge` |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default | Items per page |

**Response** `200 OK`

```json
{
  "templates": [
    {
      "id": "template_abc123",
      "name": "ProgrammingLanguage",
      "description": "A programming language entity",
      "template_type": "node",
      "properties": [
        {"name": "name", "display_name": "Name", "property_type": "string", "required": true},
        {"name": "paradigm", "display_name": "Paradigm", "property_type": "string", "required": false}
      ],
      "is_system": false,
      "icon": null,
      "color": null,
      "source_id": "src_abc123",
      "node_count": 14,
      "edge_count": 0,
      "created_at": "2026-08-01T10:00:00Z",
      "updated_at": "2026-08-01T10:00:00Z"
    }
  ],
  "pagination": {
    "page": 1,
    "page_size": 20,
    "total": 12,
    "total_pages": 1,
    "has_next": false,
    "has_prev": false
  }
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Get Source LLM Metrics

```
GET /api/v1/sources/{source_id}/llm_metrics
```

Summary of LLM usage metrics for a source, including call counts, token
consumption, cost estimates, and derived rates.

```bash
curl http://localhost/api/v1/sources/src_abc123/llm_metrics
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK`

```json
{
  "source_id": "src_abc123",
  "has_metrics": true,
  "summary": {
    "total_calls": 6,
    "successful_calls": 6,
    "failed_calls": 0,
    "retry_calls": 1,
    "first_try_successes": 5,
    "retry_successes": 1,
    "permanent_failures": 0,
    "total_input_tokens": 24000,
    "total_output_tokens": 8500,
    "wasted_tokens": 400,
    "avg_call_duration_ms": 4200,
    "total_duration_ms": 25200,
    "estimated_cost_usd": 0.0325,
    "error_counts": {},
    "model": "gpt-4o",
    "success_rate": 1.0,
    "retry_rate": 0.167,
    "waste_percentage": 0.012
  }
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### List Source LLM Calls

```
GET /api/v1/sources/{source_id}/llm_metrics/calls
```

Paginated list of individual LLM API calls made during extraction of this source.

```bash
curl "http://localhost/api/v1/sources/src_abc123/llm_metrics/calls?page=1&page_size=20&success=true"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page` | int | No | `1` | Page number (1-indexed) |
| `page_size` | int | No | Server default | Items per page |
| `success` | bool | No | `null` | Filter by success status |

**Response** `200 OK`

```json
{
  "calls": [
    {
      "id": "call_001",
      "source_id": "src_abc123",
      "success": true,
      "input_tokens": 1100,
      "output_tokens": 620,
      "duration_ms": 3800,
      "model": "gpt-4o",
      "created_at": "2026-03-09T10:00:05"
    }
  ],
  "pagination": {
    "page": 1,
    "page_size": 20,
    "total": 6,
    "total_pages": 1,
    "has_next": false,
    "has_prev": false
  }
}
```

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

## Tags

Tag endpoints are mounted at `/api/v1/sources/tags` for tag CRUD, and nested
under individual sources for tag assignment.

### List All Tags

```
GET /api/v1/sources/tags
```

Returns all tags in the current database.

```bash
curl http://localhost/api/v1/sources/tags
```

**Response** `200 OK` -- `list[TagResponse]`

```json
[
  {
    "id": "tag_001",
    "database_name": "default",
    "name": "research",
    "color": "#4dabf5",
    "description": "Research papers",
    "created_at": "2026-03-01T08:00:00"
  },
  {
    "id": "tag_002",
    "database_name": "default",
    "name": "technical",
    "color": "#66bb6a",
    "description": null,
    "created_at": "2026-03-02T09:00:00"
  }
]
```

---

### Get Tag

```
GET /api/v1/sources/tags/{tag_id}
```

Returns a single tag by ID.

```bash
curl http://localhost/api/v1/sources/tags/tag_001
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `tag_id` | string (path) | **Yes** | Tag ID |

**Response** `200 OK` -- [TagResponse](#tagresponse)

```json
{
  "id": "tag_001",
  "database_name": "default",
  "name": "research",
  "color": "#4dabf5",
  "description": "Research papers",
  "created_at": "2026-03-01T08:00:00"
}
```

| Status | Description |
|--------|-------------|
| `404` | Tag not found |

---

### Create Tag

```
POST /api/v1/sources/tags
```

Create a new tag.

```bash
curl -X POST http://localhost/api/v1/sources/tags \
  -H "Content-Type: application/json" \
  -d '{
    "name": "research",
    "color": "#4dabf5",
    "description": "Research papers"
  }'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `name` | string | **Yes** | -- | Tag name; follows the [tag rule](../../user-guide/sources.md#tags): trimmed and lower-cased, and a refused name is a `422` with the rule's message. When the database already has a tag of that name, that tag is returned and `color` and `description` are left as they were. |
| `color` | string | No | `null` | Hex color code (e.g. `#4dabf5`) |
| `description` | string | No | `null` | Tag description |

**Response** `201 Created` -- [TagResponse](#tagresponse)

| Status | Description |
|--------|-------------|
| `422` | The name breaks the tag rule |

---

### Update Tag

```
PATCH /api/v1/sources/tags/{tag_id}
```

Update tag properties. All fields are optional.

```bash
curl -X PATCH http://localhost/api/v1/sources/tags/tag_001 \
  -H "Content-Type: application/json" \
  -d '{ "name": "papers", "color": "#ff5722" }'
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `tag_id` | string (path) | **Yes** | Tag ID |
| `name` | string | No | New tag name; follows the tag rule (`422` when refused) |
| `color` | string | No | Updated hex color |
| `description` | string | No | Updated description |

**Response** `200 OK` -- [TagResponse](#tagresponse)

| Status | Description |
|--------|-------------|
| `404` | Tag not found |
| `409` | Another tag already has that name (`a tag named "papers" already exists`) |
| `422` | The name breaks the tag rule |

---

### Delete Tag

```
DELETE /api/v1/sources/tags/{tag_id}
```

Delete a tag. Removes the tag and all source-tag associations.

```bash
curl -X DELETE http://localhost/api/v1/sources/tags/tag_001
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `tag_id` | string (path) | **Yes** | Tag ID |

**Response** `204 No Content`

| Status | Description |
|--------|-------------|
| `404` | Tag not found |

---

## Source Tag Assignment

### List Tags for Source

```
GET /api/v1/sources/{source_id}/tags
```

Returns all tags assigned to a specific source.

```bash
curl http://localhost/api/v1/sources/src_abc123/tags
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK` -- `list[TagResponse]`

```json
[
  {
    "id": "tag_001",
    "database_name": "default",
    "name": "research",
    "color": "#4dabf5",
    "description": "Research papers",
    "created_at": "2026-03-01T08:00:00"
  }
]
```

---

### Edit a Source's Tags by Name

```
PATCH /api/v1/sources/{source_id}/tags
```

Add, remove or replace a source's tags by name, creating any tag the database does not have yet. Returns the source's tags after the change, sorted.

```bash
curl -X PATCH http://localhost/api/v1/sources/src_abc123/tags \
  -H "Content-Type: application/json" \
  -d '{"add": ["research", "q3"], "remove": ["draft"]}'
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `add` | string[] | No | `[]` | Tags to add |
| `remove` | string[] | No | `[]` | Tags to remove; one the source lacks is ignored |
| `replace` | string[] | No | -- | The whole new set of tags (`[]` clears them). Cannot be combined with `add` or `remove`. |

Every name follows the [tag rule](../../user-guide/sources.md#tags).

**Response** `200 OK` -- `SourceTagsResponse`

```json
{
  "source_id": "src_abc123",
  "tags": ["q3", "research"]
}
```

| Status | Description |
|--------|-------------|
| `400` | A `replace` list over 32 tags, or an `add`/`remove` that would raise the count past 32 (`a document can carry at most 32 tags; this would give it 33`), or the source is a memory (memories carry no tags) |
| `404` | Source not found |
| `422` | A name breaks the tag rule, or `replace` is sent with `add` or `remove` (`replace sets the whole list; it cannot be combined with add or remove`) |

:::note[422 in a JSON body, 400 in a query string or form]

The same bad tag is refused with `422` when it arrives in a JSON body (this route, URL import, creating or renaming a tag) and with `400` when it arrives in a query string or a form field (`GET /sources?tags=`, uploads). The message is the rule's own text either way; in a `422` (`VALIDATION_FAILED`) it is the `msg` of the first entry in `details.errors`.

:::

---

### Assign Tag to Source

```
POST /api/v1/sources/{source_id}/tags/{tag_id}
```

Assign a tag to a source.

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/tags/tag_001
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `tag_id` | string (path) | **Yes** | Tag ID |

**Response** `204 No Content`

| Status | Description |
|--------|-------------|
| `404` | Source or tag not found |

---

### Remove Tag from Source

```
DELETE /api/v1/sources/{source_id}/tags/{tag_id}
```

Remove a tag from a source.

```bash
curl -X DELETE http://localhost/api/v1/sources/src_abc123/tags/tag_001
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `tag_id` | string (path) | **Yes** | Tag ID |

**Response** `204 No Content`

| Status | Description |
|--------|-------------|
| `404` | Tag assignment not found |

---

## Page Images

Rendered page images are generated for PDF sources when vision processing is
enabled. Images are stored per-source under
`data/databases/{db_name}/images/{source_id}/` and served directly by the API.

### List Source Images

```
GET /api/v1/sources/{source_id}/images
```

Returns a list of available rendered page images for a source document.
Returns an empty list if no images have been generated.

```bash
curl http://localhost/api/v1/sources/src_abc123/images
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK` -- `list[object]`

```json
[
  {
    "filename": "page_1.png",
    "url": "/sources/src_abc123/images/page_1.png"
  },
  {
    "filename": "page_2.png",
    "url": "/sources/src_abc123/images/page_2.png"
  }
]
```

Images are sorted by filename. The `url` field is the path to pass to the
[Get Source Image](#get-source-image) endpoint.

---

### Get Source Image

```
GET /api/v1/sources/{source_id}/images/{filename}
```

Serve a specific rendered page image. Returns the image as `image/png`.
Path traversal is prevented -- the resolved path must remain within the
source image directory.

```bash
curl http://localhost/api/v1/sources/src_abc123/images/page_1.png \
  --output page_1.png
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |
| `filename` | string (path) | **Yes** | Image filename (e.g. `page_1.png`) |

**Response** `200 OK` -- PNG image binary (`Content-Type: image/png`)

| Status | Description |
|--------|-------------|
| `404` | Image file not found (also returned for structurally invalid IDs/filenames and path-traversal attempts — masked as 404 so valid IDs are not leaked) |

---

## Vision Page Retries

For image-bearing sources processed through the vision pipeline, these endpoints
inspect and retry per-page vision description tasks. The single/batch retry
endpoints require the source to still be in `vision_pending` state (pre-finalize
retry only); listing is read-only and works in any state so the per-page panel
can show post-finalize history.

### List Vision Pages

```
GET /api/v1/sources/{source_id}/vision_pages
```

Return the vision job summary and every per-page description row for the source,
ordered by `(page_number, region_index)`. `job` is `null` for text-only sources.
Read-only.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `200 OK`

| Status | Description |
|--------|-------------|
| `404` | Source not found |

---

### Retry One Vision Page

```
POST /api/v1/sources/{source_id}/vision_pages/{page_number}/retry
```

Reset one page description row to `pending` and re-enqueue its vision task.
Returns `202 Accepted`.

```bash
curl -X POST "http://localhost/api/v1/sources/src_abc123/vision_pages/1/retry?region_index=0"
```

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_id` | string (path) | **Yes** | -- | Source ID |
| `page_number` | int (path) | **Yes** | -- | Page number to retry |
| `region_index` | int (query) | No | `0` | Region index within the page |

**Response** `202 Accepted`

| Status | Description |
|--------|-------------|
| `404` | Source, vision job, or page not found |
| `409` | Source is not in `vision_pending` state |

---

### Retry Failed Vision Pages

```
POST /api/v1/sources/{source_id}/vision_pages/retry_failed
```

Reset every `failed` page description row for the source to `pending` and
re-enqueue each. Truncated pages are preserved. Returns `202 Accepted`.

```bash
curl -X POST http://localhost/api/v1/sources/src_abc123/vision_pages/retry_failed
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `source_id` | string (path) | **Yes** | Source ID |

**Response** `202 Accepted`

| Status | Description |
|--------|-------------|
| `404` | Source or vision job not found |
| `409` | Source is not in `vision_pending` state |

---

## Response Models

### SourceResponse

Full source detail model returned by get, create, and update endpoints. Contains
all lifecycle fields across indexing, extraction, commit, and LLM metrics stages.

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Source ID |
| `database_name` | string | Database this source belongs to |
| `filename` | string | Original filename |
| `filepath` | string? | Storage path |
| `file_type` | string? | File type (e.g. `pdf`, `csv`) |
| `file_size` | int? | File size in bytes |
| `title` | string? | Display title |
| `summary` | string? | The document's one-line summary, typed or model-written (`null` when it has none) |
| `source_type` | string? | Source type (e.g. `pdf`, `webpage`) |
| `origin_url` | string? | Original URL for web imports |
| `status` | string | Lifecycle status: `pending` \| `indexing` \| `vision_pending` \| `indexed` \| `awaiting_confirmation` \| `extracting` \| `mcp_extracting` \| `extracted` \| `committing` \| `committed` \| `error` |
| `enabled` | bool | Whether the source is active |
| `error_message` | string? | Error description if status is `error` |
| `error_stage` | string? | Stage where error occurred |
| `chunk_count` | int | Number of chunks created |
| `total_content_length` | int | Total character count of all chunks |
| `embedding_model` | string? | Embedding model used |
| `embedding_dimensions` | int? | Embedding vector dimensions |
| `indexing_started_at` | datetime? | When indexing started |
| `indexing_completed_at` | datetime? | When indexing finished |
| `indexing_duration_seconds` | float? | Calculated indexing duration |
| `extraction_depth` | string? | Extraction depth (`full` or `quick`) |
| `extraction_entities_count` | int | Entities extracted |
| `extraction_relationships_count` | int | Relationships extracted |
| `extraction_domain` | string? | The packs' label: the packs sorted and joined with `+` (`literary`, `historical+literary`), `generic` for the floor alone |
| `extraction_packs` | string[]? | The packs the source was extracted with (`[]` is the floor alone) |
| `extraction_domain_auto` | bool | Whether domain was auto-detected |
| `extraction_started_at` | datetime? | When extraction started |
| `extraction_completed_at` | datetime? | When extraction finished |
| `extraction_duration_seconds` | float? | Calculated extraction duration |
| `current_extraction_job_id` | string? | Active extraction job ID |
| `commit_started_at` | datetime? | When commit started |
| `commit_completed_at` | datetime? | When commit finished |
| `commit_duration_seconds` | float? | Calculated commit duration |
| `commit_nodes_created` | int | Graph nodes committed |
| `commit_edges_created` | int | Graph edges committed |
| `commit_templates_created` | int | Templates created |
| `current_step` | int? | Current processing step number |
| `total_steps` | int? | Total processing steps |
| `step_description` | string? | Current step label |
| `llm_total_calls` | int | Total LLM API calls |
| `llm_successful_calls` | int | Successful LLM calls |
| `llm_failed_calls` | int | Failed LLM calls |
| `llm_retry_calls` | int | Retried LLM calls |
| `llm_first_try_successes` | int | Calls that succeeded on first attempt |
| `llm_retry_successes` | int | Calls that succeeded after retry |
| `llm_permanent_failures` | int | Calls that permanently failed |
| `llm_total_input_tokens` | int | Total input tokens consumed |
| `llm_total_output_tokens` | int | Total output tokens generated |
| `llm_wasted_tokens` | int | Tokens wasted on failed calls |
| `llm_avg_call_duration_ms` | int? | Average call duration in ms |
| `llm_total_duration_ms` | int | Total LLM call duration in ms |
| `llm_estimated_cost_usd` | float? | Estimated cost in USD |
| `llm_error_counts` | object? | Error type breakdown |
| `llm_model` | string? | LLM model used |
| `created_at` | datetime | Creation timestamp |
| `updated_at` | datetime | Last update timestamp |
| `last_activity_at` | datetime? | Last observed pipeline activity (drives stall detection) |
| `recovery_attempts` | int | Automatic stall-recovery attempts made for this source |
| `is_paused` | bool | Whether processing for this source is paused |
| `paused_at` | datetime? | When the source was paused |
| `paused_reason` | string? | Why the source was paused |
| `extraction_domain_icon` | string? | Icon name for the extraction domain |
| `extraction_pack_icons` | object | Each extraction pack's MUI icon name, by pack (the label shows one per pack) |
| `domain_version` | string? | Version of the domain used at extraction time |
| `domain_changed_since_extraction` | bool | True when the domain plugin changed after this source was extracted |
| `confirmation_required` | bool | True while the source is parked at the domain-confirmation gate |
| `extraction_confirmed_at` | datetime? | When the domain confirmation was given |
| `detection_ranking` | array | Ranked detection candidates `[{domain, score}]` (best first); empty when detection fell back to generic |
| `detection_confidence` | float? | Winning candidate score, or `null` when low-confidence |
| `detection_low_confidence` | bool? | True when the detection heuristic fell back to generic; `null` for non-parked sources |
| `proposed_extraction_options` | object? | Full detection proposal blob the UI seeds the confirm dialog from |
| `extraction_mode` | string? | Extraction mode used (e.g. internal vs MCP-driven) |
| `skipped_duplicate` | bool? | True if this upload was skipped because its content hash matched an existing source |
| `existing_status` | string? | Status of the matching existing source when `skipped_duplicate` is true |
| `indexing_extraction_method` | string? | Text-extraction method used during loading (PDFs: `pypdf`; other types `null`) |
| `progress` | object? | User-facing 5-phase progress summary (`waiting_to_index` \| `indexing` \| `awaiting_input` \| `extracting` \| `ready`, plus `is_searchable`) |
| `user_metadata` | object? | User-defined metadata |
| `upload_options` | object | Persisted upload settings — see [UploadOptions](#uploadoptions) |
| `quality_metrics` | object | Per-stage quality counters and loader/search status — see [QualityMetrics](#qualitymetrics). Full reference: [Quality Metrics API](quality-metrics.md). |
| `stage_progress` | object | Per-LLM-stage live progress map keyed by stage name (`embedding`, `mcp_extraction`; a `vision` key can still appear on rows persisted before the queue-driven vision refactor — nothing writes new vision stage-progress rows today). Empty `{}` when the source has no in-flight or completed LLM stages. Each value is a [StageProgressRecord](#stageprogressrecord). Replaces the six `extraction_chunks_*` fields removed in migration 0030. |

`vector_indexing_status` (and `vector_indexed_at`) are **not** top-level
fields on this detail response — the field is excluded from
`SourceResponse` serialization and appears only inside `quality_metrics`
(see [Quality Metrics API](quality-metrics.md#field-reference)). They are
surfaced flat only on source *list* items
([SourceSummaryResponse](#sourcesummaryresponse), `GET /api/v1/sources`)
so the list view can render the search-status badge without loading
quality metrics. See also [Search Status](../../user-guide/search-status.md).

---

### UploadOptions

The settings the user (or default) supplied at upload time, persisted on the source row so recovery, retry, and re-extract honor them without the client having to re-pass them.

| Field | Type | Description |
|-------|------|-------------|
| `auto_analyze` | bool | Auto-queue extraction after indexing finishes |
| `extraction_depth` | string | `full` or `quick` |
| `forced_domain` | string? | The first forced pack, or `generic` for the floor alone (kept for one release); `null` for auto-detect |
| `forced_packs` | string[]? | The forced packs (`[]` is the floor alone), or `null` for auto-detect |
| `enable_normalization` | bool? | `null` = use file-type default; `true`/`false` = user override |
| `enable_vision` | bool | Use the vision model on images and scanned PDFs |
| `content_filtering` | bool | Apply domain content-exclusion rules during extraction |
| `filtering_mode` | string | `unfiltered` / `minimal` / `lenient` / `balanced` / `strict` / `maximum` |
| `enable_direction_correction` | bool? | `null` = domain/global default; `true` swaps misdirected relationships, `false` drops them |
| `protect_orphans` | bool? | `null` = domain/global default; `true` keeps every orphan entity (flagged), `false` drops the orphans that carry no description or evidence before commit (the others are always kept, flagged) |
| `enable_inverse_relationships` | bool? | `null` = global default (`true`); `false` skips inverse-edge creation at commit |
| `max_entity_degree_override` | int? | Per-source cap on relationships per entity; `null` = domain/global default |

---

### StageProgressRecord

One row from `SourceResponse.stage_progress` — live progress for a single LLM-bound stage of the import pipeline. The stage processes a known total of items (pages, chunks) and writes one record per source-id + stage-name pair. The `avg_ms` field is an exponentially-weighted moving average (α=0.3) updated on every tick, which the UI converts into a live remaining-time estimate.

Active stages today: `embedding` (per-batch), `mcp_extraction` (per-chunk). A `vision` key can still be present, but only on rows persisted before the queue-driven per-page `OP_VISION_PAGE` hand-off replaced the old per-page vision ticks — nothing in the current vision path opens a `StageProgress` for new rows.

The stage name itself is not a field on the record — it is the dict key
under `SourceResponse.stage_progress` (see above).

| Field | Type | Description |
|-------|------|-------------|
| `total` | int | Total items to process for this stage (e.g. PDF page count). |
| `processed` | int | Items finished so far. UI surfaces `processed / total`. |
| `avg_ms` | int? | EMA-smoothed milliseconds per item. `null` until the first tick. |
| `started_at` | datetime | Wall-clock time the stage opened. |
| `last_activity` | datetime | Wall-clock time of the most recent tick. |
| `completed_at` | datetime? | Wall-clock time the stage closed cleanly. `null` while in-flight. |
| `extras` | object? | Stage-specific JSON. For `mcp_extraction`: `entities_preview` and `relationships_preview` int counts surfaced in the tooltip. |

The record's lifetime: row INSERTed at stage open with `total` set and `processed=0`; UPDATEd on every tick (incrementing `processed`, refreshing `avg_ms` and `last_activity`); UPDATEd a final time at close (setting `completed_at`). Rows are FK-cascaded with the source — deleting a source removes its progress rows.

---

### QualityMetrics

The quality counters (one per `QualityCounter` member) spanning every silent-drop / silent-merge / silent-skip site of the import pipeline, plus encoding and vector-search companion fields. Counters reset to zero on `Re-extract` (`force_re_extract`); the quality grade itself is not affected.

The counters are grouped by pipeline stage; every field, stage by stage, is listed in the [Quality Metrics API](quality-metrics.md).

**Full per-field reference:** [Quality Metrics API](quality-metrics.md). The canonical enum lives at `chaoscypher_core.services.quality.counters.QualityCounter`; the SQLite adapter derives its integer-increment allowlist from the enum so new counters surface automatically.

Two counters are JSON-shaped (`loader_html_dropped_tags`, `loader_pptx_shapes_skipped`) — `dict[str, int]` per-tag / per-shape breakdowns rather than scalar totals.

---

### SourceSummaryResponse

Lightweight model used in list views. Excludes large payload fields like
`user_metadata`, detailed timestamps, and full LLM metrics. Includes a `tags`
array enriched at the API layer.

| Field | Type | Description |
|-------|------|-------------|
| `summary` | string \| null | The document's one-line summary (`null` when it has none) |
| `site_id` | string \| null | The [imported site](#docs-sites) the page belongs to (`null` otherwise) |
| `site_gone_at` | datetime \| null | When a [refresh](#refresh-site) first found the page no longer listed on its site (`null` otherwise) |
| `site_left_out` | bool | The site leaves this page out (unticked at import, or excluded by a refresh), so a check for updates does not check it. Computed only by [List Site Pages](#list-site-pages); `GET /sources` and `GET /sources/{id}` always return `false` |

Refer to the [List Sources](#list-sources) response example for the full shape.

---

### PaginatedSourcesResponse

Pagination wrapper for source list responses.

| Field | Type | Description |
|-------|------|-------------|
| `data` | SourceSummaryResponse[] | Page of source summaries |
| `pagination` | object | Pagination metadata (total, page, page_size, total_pages, has_next, has_prev) |

---

### SiteResponse

One imported site with its progress, computed from its pages.

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Site ID |
| `url` | string | The site's address |
| `title` | string | The site's title (its address until discovery names it) |
| `discovery_method` | string \| null | How the pages were found: `llms_txt`, `sitemap`, `crawl`, `none`; `null` before the first discovery |
| `status` | string | The import job's state: `queued`, `importing`, `refreshing`, `imported`, `failed` |
| `run_in_progress` | bool | A run is really queued or under way; a run whose worker was killed goes stale after the operations timeout, and a refresh or delete is then allowed |
| `page_count` | int | Pages the current discovery listed |
| `options` | object | The upload options every page is imported with |
| `error_message` | string \| null | Why a run failed |
| `created_at` | datetime | When the site was created |
| `last_checked_at` | datetime \| null | When the last run ended (imported or failed); `null` before then |
| `progress` | object | The pages counted: `total` (pages the site lists), `done` (committed, or indexed when imported without extraction), `failed` (`error`), `awaiting_confirmation`, `in_progress` (every other listed page), `gone` (pages the site no longer lists; counted only here), `by_status` (listed pages per `SourceStatus` value) |
| `excluded_pages` | string[] | The pages the site leaves out (unticked at import, the list the last refresh passed, and pages deleted from the site), as page addresses with any `.md` twin folded; every refresh keeps them out |

---

### ChunkResponse

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Chunk ID |
| `source_id` | string? | Parent source ID |
| `chunk_index` | int | Position in the document (0-indexed) |
| `content` | string | Chunk text content |
| `page_number` | int? | PDF page number |
| `start_time` | float? | Seconds into the recording where the chunk starts (audio/video sources; `null` otherwise) |
| `end_time` | float? | Seconds into the recording where the chunk ends (audio/video sources; `null` otherwise) |
| `section` | string? | Section heading |
| `group_index` | int? | Hierarchical group index |
| `char_start` | int? | Start offset into the original upload text (`null` when `citation_offset_method` is `none`) |
| `char_end` | int? | End offset into the original upload text (`null` when `citation_offset_method` is `none`) |
| `citation_offset_method` | string | How offsets were computed: `exact` \| `fuzzy` \| `none` (default `exact`) |
| `status` | string | Chunk status |
| `created_at` | datetime | Creation timestamp |
| `raw_content` | string? | Pre-cleanup text slice — detail endpoint only (excluded from list responses for payload size) |
| `chunk_metadata` | object? | Chunk metadata, notably `sentence_offsets` — detail endpoint only (excluded from list responses) |

---

### ChunkListResponse

| Field | Type | Description |
|-------|------|-------------|
| `data` | ChunkResponse[] | Page of chunks |
| `pagination` | object | Pagination metadata (`total`, `page`, `page_size`, `total_pages`, `has_next`, `has_prev`) |

---

### SourceCitationResponse

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Citation ID |
| `entity_uri` | string | URI of the cited entity |
| `entity_label` | string | Human-readable entity name |
| `entity_type` | string? | Entity template name |
| `source_id` | string | Source this citation belongs to |
| `chunk_id` | string | Chunk where the entity was found |
| `confidence` | float | Extraction confidence (0.0--1.0) |
| `extraction_method` | string | How the entity was extracted (e.g. `llm`) |
| `context_snippet` | string? | Text snippet surrounding the entity mention |
| `created_at` | datetime | Creation timestamp |

---

### SourceCitationListResponse

| Field | Type | Description |
|-------|------|-------------|
| `citations` | SourceCitationResponse[] | Page of citations |
| `total` | int | Total citations for this source |
| `page` | int | Current page number |
| `page_size` | int | Items per page |

---

### ExtractionTaskResponse

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Task ID |
| `job_id` | string | Parent extraction job ID |
| `chunk_index` | int | Chunk group index |
| `hierarchical_group_id` | string? | Group identifier for hierarchical chunking |
| `small_chunk_ids` | string[]? | Individual chunk IDs in this group |
| `status` | string | `pending` \| `queued` \| `running` \| `completed` \| `failed` |
| `created_at` | datetime | Creation timestamp |
| `queued_at` | datetime? | When queued for processing |
| `started_at` | datetime? | When LLM processing started |
| `completed_at` | datetime? | When processing finished |
| `llm_duration_ms` | int? | LLM call duration in ms |
| `retry_count` | int | Number of retries |
| `entity_count` | int | Entities extracted by this task |
| `relationship_count` | int | Relationships extracted |
| `invalid_relationship_count` | int | Invalid relationships filtered out |
| `small_chunk_numbers` | int[]? | 1-indexed chunk numbers for UI display |
| `input_text_length` | int? | Input text character count |
| `llm_response_length` | int? | LLM response character count |
| `input_tokens` | int? | Actual input token count from LLM API |
| `output_tokens` | int? | Actual output token count from LLM API |
| `context_window_available` | int? | Model context window size |
| `input_text` | string? | Full input text (only in detail view or when `include_content=true`) |
| `llm_response_json` | string? | Raw LLM JSON response (only in detail view or when `include_content=true`) |
| `filtering_log` | object? | Per-chunk filtering diagnostics (detail view only) |
| `error_message` | string? | Error message if failed |
| `error_type` | string? | Error classification |

---

### ExtractionTaskListResponse

| Field | Type | Description |
|-------|------|-------------|
| `tasks` | ExtractionTaskResponse[] | Page of extraction tasks |
| `total` | int | Total tasks for this source |
| `page` | int | Current page number |
| `page_size` | int | Items per page |

---

### ExtractionTaskStatsResponse

Aggregate statistics computed via SQL aggregates across all extraction tasks.

| Field | Type | Description |
|-------|------|-------------|
| `total_tasks` | int | Total extraction tasks |
| `context_window` | int? | LLM context window size |
| `min_input_tokens` | int? | Minimum input tokens across tasks |
| `max_input_tokens` | int? | Maximum input tokens |
| `avg_input_tokens` | int? | Average input tokens |
| `min_output_tokens` | int? | Minimum output tokens |
| `max_output_tokens` | int? | Maximum output tokens |
| `avg_output_tokens` | int? | Average output tokens |
| `min_total_tokens` | int? | Minimum total tokens (input + output) |
| `max_total_tokens` | int? | Maximum total tokens |
| `avg_total_tokens` | int? | Average total tokens |
| `min_utilization` | float? | Minimum context window utilization % |
| `max_utilization` | float? | Maximum utilization % |
| `avg_utilization` | float? | Average utilization % |
| `min_duration_ms` | int? | Minimum LLM call duration in ms |
| `max_duration_ms` | int? | Maximum duration |
| `avg_duration_ms` | int? | Average duration |
| `total_entities` | int | Total entities across all tasks |
| `avg_entities_per_task` | float | Average entities per task |
| `total_relationships` | int | Total relationships |
| `avg_relationships_per_task` | float | Average relationships per task |
| `total_retries` | int | Total retry attempts |
| `max_retries_single_task` | int | Most retries on a single task |
| `total_invalid_relationships` | int | Total invalid relationships filtered |
| `avg_invalid_per_task` | float | Average invalid relationships per task |
| `total_entities_filtered` | int | Entities removed by pipeline filtering |
| `total_relationships_filtered` | int | Relationships removed by filtering |
| `filtering_stage_summary` | object[]? | Per-stage filtering breakdown |
| `system_prompt` | string? | System prompt used for extraction |
| `extraction_rules_template` | string? | Extraction rules portion of the prompt |
| `user_instructions` | string? | User-provided instructions appended to the Pass 1 entity prompt |
| `user_instructions_template` | string? | The Pass 1 entity prompt template the instructions ride on |
| `relationship_instructions` | string? | The Pass 2 relationship prompt template, shown next to `user_instructions` on the Processing tab |
| `entity_templates` | string? | Entity template portion |
| `relationship_templates` | string? | Relationship template portion |
| `domain_guidance` | string? | Domain-specific guidance |
| `domain_examples` | string? | Domain-specific examples |

---

### TagResponse

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Tag ID |
| `database_name` | string | Database this tag belongs to |
| `name` | string | Tag display name |
| `color` | string? | Hex color code |
| `description` | string? | Tag description |
| `created_at` | datetime | Creation timestamp |
