---
title: Publishing Packages
description: Export your Chaos Cypher knowledge graph as a CCX package and publish it to Lexicon Hub so others can import your entities, relationships and templates.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';
import CallingTheApi from '../_partials/_calling-the-api.md';
import PreviewBanner from "@site/src/components/PreviewBanner";

<PreviewBanner service="Lexicon Hub" />

# Publishing Packages

Share your extracted knowledge with the community by publishing CCX packages to the Lexicon Hub.

<CallingTheApi />

## Prerequisites

1. **Authenticate** — Run `chaoscypher lexicon login` to connect to the Hub (see [Authentication](authentication.md))
2. **Export** — Create a CCX package from your knowledge graph

## Creating a Package

Before publishing, export your knowledge graph as a CCX package:

<Tabs>
<TabItem value="cli" label="CLI">


```bash
# Export everything
chaoscypher graph package export --output my-knowledge.ccx

# Export only templates (share your schema)
chaoscypher graph package export --output my-templates.ccx \
  --no-knowledge --no-workflows --no-sources --no-lenses

# Export only knowledge (share your data)
chaoscypher graph package export --output my-data.ccx \
  --no-templates --no-workflows

# Export from a specific database
chaoscypher graph package export -d research -o research-export.ccx
```

</TabItem>
<TabItem value="api" label="API">


```bash
# Full export (returns task_id for async processing)
curl -X POST "http://localhost/api/v1/exports?include_templates=true&include_knowledge=true"
```

</TabItem>
</Tabs>


### Inspecting Before Publishing

Review what's in your package before uploading:

```bash
chaoscypher lexicon info ./my-knowledge.ccx --local
```

``` { .text .no-copy }
Package: my-knowledge.ccx

╭───────────── Package Info ─────────────╮
│ my-knowledge.ccx                       │
│ Compressed: 245.3 KB                   │
│ Uncompressed: 1.2 MB                   │
╰────────────────────────────────────────╯

Files: (9 total)
  - mimetype
  - manifest.json
  - context.jsonld
  - knowledge.jsonld
  - graphs/chaoscypher.templates.jsonld
  - graphs/chaoscypher.statistics.jsonld
  - sources.jsonl
  - shapes.ttl
  - assets/graph_preview.png

Archive size: 245.3 KB
```

## Publishing

<Tabs>
<TabItem value="cli" label="CLI">


```bash
# Publish as public (default)
chaoscypher push my-knowledge.ccx

# Publish with a release message
chaoscypher push my-knowledge.ccx --message "Initial release — medical ontology v1"

# Publish as private
chaoscypher push my-knowledge.ccx --private

# Skip confirmation prompt
chaoscypher push my-knowledge.ccx --force

# Leave out the file names of documents that have no title
chaoscypher push my-knowledge.ccx --no-file-names
```

A document without a title is named by its file name, and everyone who can open the package sees it. `push` lists these documents before it asks. With `--no-file-names` such a document is called "Untitled document" where the package is imported, numbered when there are several.

A package exported by version 0.8 or earlier also names the document's file on every entity. `push` removes those names. It cannot change a signed package, so it lists the names there; export the package again to leave them out.

Such a package does not mark which titles are file names. `push` takes a title that ends like one (`report.pdf`) for a file name, lists it, and leaves it out with `--no-file-names`.

When `--no-file-names` leaves a name out, it also removes a graph preview that may have it drawn on it: in a package without a title, with one document or without its sources. The text of your documents is not changed, so a file name written in it stays.

``` { .text .no-copy }
Pushing package: my-knowledge
  File: my-knowledge.ccx
  Size: 245.3 KB
  Visibility: Public

Proceed with upload? [Y/n]: y

Uploading my-knowledge... ━━━━━━━━━━━━━━━━━━━━━ 245.3 KB

✓ Upload queued for my-knowledge v1.0.0
  Status: queued
  Job ID: job_1a2b3c

Once processing completes, share with:
  chaoscypher pull my-knowledge
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl -X POST "http://localhost/api/v1/lexicon/upload?public=true&message=Initial+release" \
  -F "file=@my-knowledge.ccx"
```

</TabItem>
</Tabs>


## Visibility

| Visibility | Who can see it | Who can download it |
|------------|---------------|---------------------|
| **Public** | Everyone | Everyone |
| **Private** | Only you | Only you |

Public packages appear in search results and can be downloaded by anyone. Private packages are only visible and downloadable by the authenticated owner.

## Versioning

Each upload creates a new version of the package. The Lexicon Hub tracks version history, so users can pull specific versions:

```bash
# Users can pull any published version
chaoscypher pull your-username/package-name --version 1.2.0
```

## Best Practices

- **Write clear descriptions** — Help others understand what your package contains and what domain it covers
- **Use tags** — Add relevant tags so your package is discoverable in filtered searches
- **Include templates** — Sharing templates alongside knowledge helps others understand your schema
- **Version meaningfully** — Publish new versions when you add significant new data or fix extraction issues
- **Start public** — Public packages grow the community; use private only for proprietary data
