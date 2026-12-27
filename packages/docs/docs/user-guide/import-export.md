---
id: import-export
title: Import & Export
description: Export and import knowledge graphs using the CCX format — share nodes, edges, templates and sources between databases or with the Lexicon Hub community.
---

import CallingTheApi from '../_partials/_calling-the-api.md';

# Import & Export

Export and import knowledge graphs using the CCX (Chaos Cypher eXchange) format. Share your extracted knowledge with others or move it between databases and instances.

<CallingTheApi />

## CCX Format

CCX is a compressed archive format with the `.ccx` file extension. A CCX package bundles knowledge graph data and can include:

| Component | Description |
|-----------|-------------|
| **Templates** | Node and edge type definitions |
| **Knowledge** | Graph nodes and edges with properties |
| **Workflows** | Workflow trigger rows only — not workflow definitions, and the importer skips them today. Back up workflows with the [JSON workflow export](../reference/api/workflows.md#export-and-import) |
| **Sources** | Document metadata, chunks, citations, and tags |

## Exporting

### Full Graph Export

Export the entire knowledge graph from the current database:

```bash
curl -X POST "http://localhost/api/v1/exports?include_templates=true&include_knowledge=true&include_workflows=true&include_sources=true&include_embeddings=false"
```

Returns a `task_id` — the export runs asynchronously. Poll `GET /api/v1/queue/tasks/{task_id}` until the task completes, then download the `.ccx` via `GET /api/v1/queue/tasks/{task_id}/result`. See the [Queue API reference](../reference/api/queue.md) for task-status details.

### Source-Filtered Export

Export only data related to specific sources:

```bash
curl -X POST "http://localhost/api/v1/exports/by_sources?include_templates=true&include_embeddings=false" \
  -H "Content-Type: application/json" \
  -d '["source-id-1", "source-id-2"]'
```

This exports:

- Entities with citations from the specified sources
- Edges where both endpoints are in the entity set
- Source metadata, chunks, citations, and tags
- Linked templates (optional)

### Selective Components

Toggle individual components to export exactly what you need. The four component flags (`include_templates`, `include_knowledge`, `include_workflows`, `include_sources`) default to `true` — set any to `false` to exclude that component.

`include_embeddings` defaults to `false`; enable it only when migrating between instances that use the same embedding model. It is accepted on both `POST /exports` and `POST /exports/by_sources`.

### Web UI

- **Full-graph export** — open **Settings** → **General** → **Import & Export** and click **Export**. Choose which components to include (templates, knowledge, workflows, sources, embeddings) and the browser downloads a `.ccx` file. Exporting requires a Package Name, set under **Settings** → **General** → **Import & Export** → **Export Defaults**.
- **Per-source export** — on the **Sources** page, open a source's action menu and choose **Export Source** to download a `.ccx` scoped to that source.

## Importing

Import a CCX package into the current database:

```bash
curl -X POST "http://localhost/api/v1/exports/import?merge=false" \
  -F "file=@package.ccx"
```

| Mode | Behavior |
|------|----------|
| `merge=false` (default) | Always creates fresh, self-contained templates |
| `merge=true` | Reuses a local template that shares a name |

The `merge` flag controls **template handling only**. Import is always
additive — entities, edges, and sources upsert by their CCX IRI, and existing
data is never cleared.

Import runs asynchronously — poll `GET /api/v1/queue/tasks/{task_id}` and fetch the outcome from `GET /api/v1/queue/tasks/{task_id}/result` when complete. The result includes counts of imported templates, nodes, edges, and workflows, plus any errors or warnings.

**A package from before the core entity types** (exported from a database whose nodes carry old type names such as `Character`) is imported onto the core types: each node is stored under its core type with the old name as its `entity_subtype` (read with the packs the package's sources were extracted with), a name the mapping table does not hold is kept as a `Concept` flagged `unplaced_type` with `written_type`, and the package's old per-type node templates are not created: their nodes take their core type's template. Relationships are imported as they are. The result's `core_types_mapped` lists what moved, by old type:

```json
"core_types_mapped": {
  "Character": {"core_type": "Person", "count": 212},
  "Military Unit": {"core_type": "Organization", "count": 18},
  "Zorblat": {"core_type": "Concept", "count": 1, "unplaced": true}
}
```

A package already on the core types maps nothing (`{}`). This is how a database from before the core types is brought onto them: see [Upgrading](../getting-started/upgrading.md#databases-from-before-the-core-entity-types).

In the web UI, import a `.ccx` from **Settings** → **General** → **Import & Export** — click **Import** and select the file.

## Lexicon Hub

CCX packages can be shared with the community through [Lexicon Hub](https://lexicon.chaoscypher.com) — a central registry for discovering, downloading, and publishing knowledge packages.

```bash
# Search for packages
chaoscypher lexicon search "medical ontology"

# Download a package
chaoscypher pull john/medical-ontology

# Import into your database (the pulled file is found by name)
chaoscypher graph package load john-medical-ontology.ccx

# Or mount it for an MCP client in one step (pull + import + serve)
chaoscypher mount john/medical-ontology

# Publish your own
chaoscypher push my-knowledge.ccx
```

For full details, see the [Lexicon Hub guide](../lexicon-hub/index.md).
