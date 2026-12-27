---
title: Lexicon Hub
description: Lexicon Hub is a community registry for CCX knowledge packages — share extracted entities, relationships, templates and sources, or pull packages to jumpstart your graph.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';
import CallingTheApi from '../_partials/_calling-the-api.md';
import PreviewBanner from "@site/src/components/PreviewBanner";

<PreviewBanner service="Lexicon Hub" />

# Lexicon Hub

<p className="tagline" style={{textAlign: "center", fontSize: "1.2rem", opacity: 0.8, marginBottom: "2rem"}}>Share, discover, and reuse knowledge packages from the community</p>

Lexicon Hub is a central registry for **CCX knowledge packages** — portable archives containing templates, entities, relationships and the sources they came from. Publish your extracted knowledge for others to build on, or pull community packages to jumpstart your own projects.

<CallingTheApi />

## How It Works

```mermaid
graph LR
    A[Extract Knowledge] --> B[Export as CCX]
    B --> C[Push to Hub]
    C --> D[Community Discovers]
    D --> E[Pull Package]
    E --> F[Import to Graph]

    style A fill:#12121e,stroke:#7b2ff7,color:#e0e0f0
    style B fill:#12121e,stroke:#7b2ff7,color:#e0e0f0
    style C fill:#12121e,stroke:#ff2d95,color:#e0e0f0
    style D fill:#12121e,stroke:#ff2d95,color:#e0e0f0
    style E fill:#12121e,stroke:#ff6d00,color:#e0e0f0
    style F fill:#12121e,stroke:#ff6d00,color:#e0e0f0
```

## What a Package Can Contain

A package can carry any combination of these components (chosen at export
time — this is a description of contents, not a hub filter):

| Contents | Description | Use Case |
|----------|-------------|----------|
| **Full** | Complete knowledge graph — templates, entities, relationships, sources | Share a fully extracted knowledge base |
| **Templates** | Node and edge type definitions only | Share domain schemas (medical, legal, technical) |
| **Knowledge** | Graph entities and relationships | Share extracted data without schema definitions |
| **Sources** | Document text, citations and tags | Let others check where a fact comes from |

Workflows are not shared through packages: a package holds [trigger rows only](../reference/ccx-format.md#10-producer-notes-chaoscypher), and an import skips them.

Packages advertise **conformance classes** (e.g. `ccx-core`) describing which
parts of the CCX spec they satisfy; the hub's search filters on
`conformance_class`.

## Quick Start

### Pull a package

<Tabs>
<TabItem value="cli" label="CLI">


```bash
# Search for packages
chaoscypher lexicon search "medical ontology"

# Download a package
chaoscypher pull john/medical-ontology

# Import into your database (the pulled file is found by name)
chaoscypher graph package load john-medical-ontology.ccx

# Or mount it straight into an AI assistant over MCP (pull + import + serve)
chaoscypher mount john/medical-ontology
```

</TabItem>
<TabItem value="web-ui" label="Web UI">


1. Navigate to **Lexicon** in the sidebar
2. Search for packages by keyword
3. Click **Import** to download and import one

</TabItem>
<TabItem value="api" label="API">


```bash
# Search packages
curl "http://localhost/api/v1/lexicon/search?query=medical&sort_by=stars"

# Get package details
curl "http://localhost/api/v1/lexicon/r/john/medical-ontology"
```

</TabItem>
</Tabs>


### Publish a package

<Tabs>
<TabItem value="cli" label="CLI">


```bash
# Login to Lexicon Hub
chaoscypher lexicon login

# Export your knowledge graph
chaoscypher graph package export --output my-knowledge.ccx

# Publish to the Hub
chaoscypher push my-knowledge.ccx --message "Initial release"
```

</TabItem>
<TabItem value="api" label="API">


```bash
# Upload a package (requires authentication)
curl -X POST "http://localhost/api/v1/lexicon/upload?public=true&message=Initial+release" \
  -F "file=@my-knowledge.ccx"
```

</TabItem>
</Tabs>


## What's in a Package?

A CCX (Chaos Cypher eXchange) package is a compressed archive with a flat layout:

```
my-package.ccx
├── mimetype                              # CCX media-type marker
├── manifest.json                         # Package metadata and checksums
├── context.jsonld                        # JSON-LD vocabulary/context
├── knowledge.jsonld                      # Graph nodes and edges (default graph)
├── graphs/
│   ├── chaoscypher.templates.jsonld      # Node and edge type definitions
│   ├── chaoscypher.workflows.jsonld      # Workflow trigger rows (an import skips them)
│   └── chaoscypher.statistics.jsonld     # Cached package statistics
├── sources.jsonl                         # Source records
├── shapes.ttl                            # SHACL shapes (optional)
├── assets/graph_preview.png              # Graph thumbnail (optional)
└── signatures/                           # Package signatures (optional)
```

The default `knowledge.jsonld` graph is always present (empty for an
à-la-carte export), and app-specific named graphs under `graphs/` are included
only when their component is in the export. Packages are versioned, checksummed, and can be public or private. The manifest includes metadata like author, description, tags, and compatibility information.

## Authentication

Lexicon Hub supports two authentication methods:

| Method | Best For | How |
|--------|----------|-----|
| **Device Authorization** | Interactive use (recommended) | Browser-based OAuth — `chaoscypher lexicon login` |
| **Token** | CI/CD pipelines | Direct token — `chaoscypher lexicon login --token TOKEN` |

See [Authentication](authentication.md) for setup details.

## Configuration

Configure the Lexicon Hub connection in [`settings.yaml`](../getting-started/configuration.md):

```yaml
lexicon:
  url: https://lexicon.example.com    # Hub server URL
  api_path: /api/v1                    # API base path
  timeout: 60                          # Request timeout (seconds)
```

Or set the `LEXICON_URL` environment variable:

```bash
export LEXICON_URL=https://lexicon.example.com
```

## Next Steps

- **[Discovering Packages](discovering.md)** — Search, browse, and pull packages from the community
- **[Publishing Packages](publishing.md)** — Export and share your knowledge with others
- **[Authentication](authentication.md)** — Connect to Lexicon Hub
- **[CLI Reference](../reference/cli/lexicon.md)** — Complete CLI command reference
- **[API Reference](../reference/api/lexicon.md)** — REST API endpoints
