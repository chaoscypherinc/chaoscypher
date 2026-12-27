---
title: Exports API
description: Export and import knowledge graph data as CCX 3.0 packages — async endpoints with task polling to download nodes, edges, templates, sources, and workflows.
---

# Exports

Export and import knowledge graph data using the CCX 3.0 package format.

All endpoints are prefixed with `/api/v1/exports`. Every operation is
asynchronous -- the server returns `202 Accepted` with a `task_id` you can poll
to track progress and download results.

---

## Polling Workflow

All three endpoints follow the same async pattern:

1. Call the endpoint -- receive a `task_id` in the response.
2. Poll [`GET /api/v1/queue/tasks/{task_id}`](queue.md#get-task) until `status` is `"completed"`.
3. Fetch the result:
    - **Exports:** Download the `.ccx` file via [`GET /api/v1/queue/tasks/{task_id}/result`](queue.md#get-task-result).
    - **Imports:** Retrieve import statistics via the same result endpoint.

```bash
# Poll task status
curl http://localhost/api/v1/queue/tasks/{task_id}
```

```json
{
  "task_id": "task_abc123",
  "status": "completed"
}
```

---

## Full Export

```
POST /api/v1/exports
```

Queue a full knowledge graph export as a `.ccx` file. Select which graph
components to include via query parameters.

```bash
curl -X POST "http://localhost/api/v1/exports?include_templates=true&include_knowledge=true&include_workflows=true&include_sources=true"
```

### Query Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `include_templates` | bool | No | `true` | Include user-created templates plus every template the exported nodes and edges use (system templates included) |
| `include_knowledge` | bool | No | `true` | Include knowledge graph nodes and edges |
| `include_workflows` | bool | No | `true` | Include workflow trigger rows only (no workflow definitions or steps); the importer skips them with a warning — see [CCX format § 10](../ccx-format.md#10-producer-notes-chaoscypher) |
| `include_sources` | bool | No | `true` | Include document sources and metadata |
| `include_embeddings` | bool | No | `false` | Include embedding vectors (for same-model migration) |

### Export Contents

| Component | What is Included |
|-----------|-----------------|
| **Templates** | User-created node and edge templates |
| **Knowledge** | All knowledge graph nodes and edges |
| **Workflows** | Workflow trigger rows only — not workflow definitions or steps, and the importer skips them; see [CCX format § 10](../ccx-format.md#10-producer-notes-chaoscypher) |
| **Sources** | Document sources with chunks and metadata. Each source record carries its tags as `keywords` and its one-line summary as `abstract` (omitted when it has none); see [CCX format](../ccx-format.md). |
| **Embeddings** | Embedding vectors for nodes and chunks (opt-in, excluded by default to reduce file size) |

### Response `202 Accepted` -- ExportResponse

```json
{
  "task_id": "task_abc123",
  "status": "queued",
  "message": "Graph export queued. Use /api/v1/queue/tasks/{task_id}/result to download when complete."
}
```

### Examples

Export only knowledge nodes and edges (no templates, workflows, or sources):

```bash
curl -X POST "http://localhost/api/v1/exports?include_templates=false&include_workflows=false&include_sources=false"
```

---

## Import CCX

```
POST /api/v1/exports/import
```

Upload and import a `.ccx` package file. The file is sent as multipart form
data.

```bash
curl -X POST "http://localhost/api/v1/exports/import?merge=false" \
  -F "file=@my-export.ccx"
```

### Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `file` | file | **Yes** | -- | `.ccx` package file to import |
| `merge` | bool (query) | No | `false` | Template handling only: reuse a local template that shares a name (`true`) or always create fresh, self-contained templates (`false`). Import is always additive — existing data is never cleared. |

### Template Handling

| Mode | Behavior |
|------|----------|
| `merge=false` (default) | Always creates fresh, self-contained templates |
| `merge=true` | Reuses a local template that shares a name |

Import is **always additive**: entities, edges, and sources upsert by their
CCX IRI, and existing data is never cleared. Each imported source is recorded
as attesting the entities and edges it cites, with the package's own content for each;
an entity a source outside the package already shares (it was merged into the
same node) is rebuilt from every source's content, which can change its label
and home source, so deleting any one source later removes only what that
source said. An entity only the package's own sources cite is left as the
package wrote it. See
[Knowledge Graph Storage](../../architecture/graph-storage.md#provenance-membership-and-the-enabled-filter).

### Response `202 Accepted` -- ImportResponse

```json
{
  "task_id": "task_def456",
  "status": "queued",
  "message": "CCX import queued for file: my-export.ccx. Use /api/v1/queue/tasks/{task_id}/result to get results."
}
```

### Import Results

When the task completes, [`GET /api/v1/queue/tasks/{task_id}/result`](queue.md#get-task-result) returns
statistics about the import:

- Number of templates imported
- Number of nodes imported
- Number of edges imported
- Number of workflows imported (always 0: an import skips the trigger rows)
- Any errors or warnings

Each source's `keywords` become its tags, checked by the [tag rule](../../user-guide/sources.md#tags): a keyword the rule refuses is skipped, and keywords past the 32-tag cap are left off, each with a warning naming the source (`source "<name>": …`). Its `abstract` becomes its summary; one longer than `source_processing.summary_max_chars`, or not text, is skipped with a warning and the import goes on. No model is called during an import. On a re-import into the same database a source takes its title and summary from the package again, replacing a local edit (a package without an `abstract` keeps the local summary), and its keywords are added to its current tags.

A package whose declared ed25519 signature does not verify against its manifest bytes is refused (the task fails with `package signature failed`); a package with no signature imports as before, and a signature kind this install cannot verify is logged and skipped.

### Errors

| Status | Cause |
|--------|-------|
| `400` | Invalid CCX file format |
| `400` | Upload exceeds the configured `max_upload_bytes` size limit (`VALIDATION_ERROR` — this route is exempt from the generic 413 body-size middleware) |
| `503` | Operations service unavailable |

---

## Source-Filtered Export

```
POST /api/v1/exports/by_sources
```

Queue an export containing only data related to specific sources. Useful when
you want to extract knowledge that originated from particular documents.

The list of source UUIDs is sent as a JSON request body. Component toggles are
query parameters.

```bash
curl -X POST "http://localhost/api/v1/exports/by_sources?include_templates=true" \
  -H "Content-Type: application/json" \
  -d '["src_abc123", "src_def456"]'
```

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| (root) | `list[string]` | **Yes** | List of source UUIDs to include in the export |

### Query Parameters

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `include_templates` | bool | No | `true` | Include templates linked to or used by the specified sources |
| `include_embeddings` | bool | No | `false` | Include embedding vectors (for same-model migration) |

### What Gets Exported

- **Entities** attested by (members of) the specified sources
- **Edges** where both endpoints are in the entity set (referential integrity)
- **Templates** the sources own (`source_id`) and templates used by exported entities
- **Source metadata** (tags as `keywords`, the summary as `abstract`), chunks and citations

### Response `202 Accepted` -- ExportResponse

```json
{
  "task_id": "task_ghi789",
  "status": "queued",
  "message": "Source-filtered export queued for 2 sources. Use /api/v1/queue/tasks/{task_id}/result to download when complete."
}
```

---

## Response Models

### ExportResponse

Returned by `POST /exports` and `POST /exports/by_sources`.

| Field | Type | Description |
|-------|------|-------------|
| `task_id` | string | Unique task identifier for polling |
| `status` | string | Initial status (`"queued"`) |
| `message` | string | Human-readable description with polling instructions |

### ImportResponse

Returned by `POST /exports/import`.

| Field | Type | Description |
|-------|------|-------------|
| `task_id` | string | Unique task identifier for polling |
| `status` | string | Initial status (`"queued"`) |
| `message` | string | Human-readable description with polling instructions |
