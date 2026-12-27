---
title: Discovering Packages
description: Search and download knowledge packages from the Lexicon Hub community via the web UI, CLI, or REST API — no account required for public packages.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';
import CallingTheApi from '../_partials/_calling-the-api.md';
import PreviewBanner from "@site/src/components/PreviewBanner";

<PreviewBanner service="Lexicon Hub" />

# Discovering Packages

Find and download knowledge packages from the Lexicon Hub community.

<CallingTheApi />

## Searching

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. Navigate to **Lexicon** in the sidebar
2. Enter a search query — the search covers package names, descriptions, and tags
3. Sort the results, for example by downloads or stars

</TabItem>
<TabItem value="cli" label="CLI">


```bash
# Search by keyword
chaoscypher lexicon search "machine learning"

# Filter by author
chaoscypher lexicon search "nlp" --author john

# Filter by tag
chaoscypher lexicon search "research" --tag biomedical

# Sort by downloads
chaoscypher lexicon search "ontology" --sort downloads

# Limit results
chaoscypher lexicon search "science" --limit 5
```

</TabItem>
<TabItem value="api" label="API">


```bash
# Basic search
curl "http://localhost/api/v1/lexicon/search?query=medical"

# With filters
curl "http://localhost/api/v1/lexicon/search?query=finance&sort_by=stars&conformance_class=ccx-core"

# Paginated
curl "http://localhost/api/v1/lexicon/search?query=science&page=2&limit=10"
```

</TabItem>
</Tabs>


### Sort Options

| Sort | Description |
|------|-------------|
| `relevance` | Best match for your query (default for keyword searches) |
| `downloads` | Most downloaded first |
| `stars` | Most starred first |
| `newest` | Most recently created |
| `updated` | Most recently updated |
| `name` | Alphabetical |

The CLI `--sort` flag and the REST API's `sort_by` parameter both accept all of these values.

### Conformance Classes

The search API's `conformance_class` parameter filters by which parts of the
CCX spec a package satisfies (e.g. `ccx-core`). What a package *contains*
(templates, knowledge, sources, or a combination) is a property of how it
was exported and is described by its metadata — it is not a search filter.

## Viewing Package Details

Before downloading, inspect a package's metadata:

<Tabs>
<TabItem value="cli" label="CLI">


```bash
chaoscypher lexicon info john/medical-ontology
```

``` { .text .no-copy }
Package: john/medical-ontology

╭───────────────── Package Info ─────────────────╮
│ medical-ontology                               │
│ Version: 2.1.0                                 │
│ Owner: john                                    │
│ Comprehensive medical terminology ontology     │
╰────────────────────────────────────────────────╯

Details:
  Conformance: ccx-core
  Signed: no
  Downloads: 3,200
  Stars: 48
  Versions: 5
  Created: 1750415400000
  Updated: 1768918920000

To install:
  chaoscypher pull john/medical-ontology
```

View a specific version:

```bash
chaoscypher lexicon info john/medical-ontology --version 1.2.0
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl "http://localhost/api/v1/lexicon/r/john/medical-ontology"
```

</TabItem>
</Tabs>


## Downloading Packages

<Tabs>
<TabItem value="cli" label="CLI">


```bash
# Download latest version
chaoscypher pull john/medical-ontology

# Download specific version
chaoscypher pull john/medical-ontology --version 1.2.0

# Download, and unpack a copy into the current folder to look inside
chaoscypher pull john/medical-ontology --extract

# Download to a directory of your own (lexicon list and remove do not see it)
chaoscypher pull john/medical-ontology --output ./packages/
```

`pull` saves the package in the packages directory, where [`lexicon list`](#list-installed) finds it. Import it into your database by its file name, from any folder:

```bash
chaoscypher graph package load john-medical-ontology.ccx
```

</TabItem>
<TabItem value="api" label="API">


Packages are downloaded through the Lexicon Hub URL directly. Use the search or info endpoints to get the package metadata, then download via the Hub's download URL.

</TabItem>
</Tabs>


## Managing Installed Packages

### List Installed

<Tabs>
<TabItem value="cli" label="CLI">


```bash
# List every package pull and mount have downloaded
chaoscypher lexicon list

# JSON output for scripting
chaoscypher lexicon list --format json

# Simple format (names only)
chaoscypher lexicon list --format simple

# Show each package's file path
chaoscypher lexicon list --all
```

</TabItem>
</Tabs>


### Remove a Package

<Tabs>
<TabItem value="cli" label="CLI">


```bash
# Remove a package (with confirmation)
chaoscypher lexicon remove john/medical-ontology

# Remove a specific version (or --all for every one)
chaoscypher lexicon remove john/medical-ontology --version 1.2.0

# Skip confirmation
chaoscypher lexicon remove john/medical-ontology --force
```

</TabItem>
</Tabs>


:::tip

Removing a package from your local cache does not affect data already imported into your databases. It only removes the `.ccx` file.

:::
