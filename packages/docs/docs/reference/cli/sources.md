---
title: Source Commands
description: Upload, process, search, and evaluate document sources from the CLI — add files or URLs, trigger extraction, and query your knowledge graph with chaoscypher source.
---

# Source Commands

The `source` command group manages document sources -- uploading, processing, searching, and quality evaluation.

```bash
chaoscypher source --help
```

---

## Add Sources

Upload files, directories, or URLs for processing through the full pipeline: upload, index, extract, and commit.

```bash
# Single file
chaoscypher source add document.pdf

# Multiple files
chaoscypher source add doc1.pdf doc2.txt notes.md

# Directory (all supported files, non-recursive)
chaoscypher source add ./research-papers/

# URL
chaoscypher source add https://example.com/article

# Every page of a docs site, as one site (see Import a Docs Site below)
chaoscypher source add https://docs.example.com --site

# Fast extraction (~30 seconds)
chaoscypher source add document.pdf --quick

# Force a specific extraction pack (--domain is an alias of --pack)
chaoscypher source add document.pdf --pack technical

# Extract with two packs on the floor every source has
chaoscypher source add novel.txt --pack historical --pack literary

# Index only (no LLM required)
chaoscypher source add document.pdf --index-only

# Enable content normalization (OCR cleaning, encoding fixes)
chaoscypher source add document.pdf --normalize

# Target a specific database
chaoscypher source add document.pdf --database research
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--quick` | | Fast extraction: samples `analysis.quick_sample_size` chunk groups (default 5) |
| `--skip-extract` | | Skip LLM entity extraction |
| `--skip-index` | | Skip indexing (use existing chunks) |
| `--skip-commit` | | Extract but don't commit to graph |
| `--skip-embeddings` | | Skip embedding generation during indexing (faster) |
| `--index-only` | | Stop after indexing (no extraction or commit) |
| `--extract-only` | | Stop after extraction (skip commit) |
| `--normalize` / `--no-normalize` | | Force content normalization on or off (OCR cleaning, encoding fixes). Omit to use the file-type default. |
| `--vision` / `--no-vision` | | Use the vision model on images and scanned PDFs (default: on). |
| `--content-filtering` / `--no-content-filtering` | | Apply domain content-exclusion rules during extraction (default: on). |
| `--filtering-mode MODE` | | Extraction filtering mode preset: `maximum`, `strict`, `balanced`, `lenient`, `minimal`, `unfiltered`. Overrides the domain default. See [Filtering Modes](../filtering-modes.md). |
| `--pack PACK` | | Pack to extract with; repeat for several (`--domain` is an alias). See [Extraction Domains](#extraction-domains). |
| `--no-confirm` | `-y` | Skip the domain confirmation gate and extract immediately with the auto-detected domain. |
| `--skip-duplicates` | | Skip upload if identical content already exists (matched by SHA-256 hash). |
| `--database DATABASE` | `-d` | Target database (default: the current database — see [Database selection](index.md#database-selection)) |
| `--verbose` | `-v` | Show real-time processing logs |
| `--quiet` | `-q` | Minimal output (just OK/FAILED) |
| `--json` | | Output results as JSON |
| `--resume` | `-r` | Interactive picker for resuming pending files |
| `--site` | | Import every page of the docs site at the one URL given, as one site. See [Import a Docs Site](#import-a-docs-site). |
| `--yes` | | With `--site`: import without asking, once it has shown what it found. |
| `--exclude URL` | | With `--site`: leave this page out (repeatable, the page's full address); a refresh keeps it out too. Without `--site` it is a usage error. |
| `--tag TAG` | | Tag the document; repeat for several. Follows the [tag rule](../../user-guide/sources.md#tags); a refused tag prints the rule's message and nothing is added. With `--skip-duplicates`, a document already there (the same content) gets the tags added to its own; without it, adding the same file again creates a second document carrying only the new tags. With `--site`, every page carries them, including pages a later `source site refresh` finds; re-adding an imported site with `--tag` adds the tags to all its pages. |
| `--summary TEXT` | | The document's one-line summary, used instead of a model-written one; with `--skip-duplicates` it replaces the summary of a document already there. Refused with `--site` (`Error: a site's pages do not share one summary`). |

`--tag` and `--summary` cannot be combined with resuming a file (`--resume` or a file ID): a resumed run adds nothing new, so they are refused rather than dropped.

:::info[CLI flags match the API contract]

The `--vision/--no-vision`, `--content-filtering/--no-content-filtering`,
`--normalize/--no-normalize`, `--filtering-mode`, and `--skip-duplicates`
flags map 1-to-1 to the equivalent fields on the [POST /sources](../api/sources.md#upload-single-file)
upload endpoint. Whatever you can do via the API you can do via the
CLI, and vice versa — there's no longer a feature gap between the two.

The choices you set here persist on the source row, so a later
`Re-extract` (or a worker recovery) reuses them automatically.

:::

### Extraction Domains

Every source extracts with the floor (`generic`: the eight core types and the
core relationship labels) plus the packs it chooses. `--pack` is repeatable;
`auto` (default) detects, and detection proposes up to two packs; `generic`
alone is the floor alone.

Available packs: `technical`, `scientific`, `medical`, `legal`, `financial`, `news`, `educational`, `biographical`, `historical`, `literary`, `philosophical`, `political`, `theological`, `cybersecurity`, `design`, `intelligence`, `investigation`, `reference`, `personal` (facts from a chat, for memory). See [Extraction Domains](../../user-guide/domains.md) for what each domain extracts.

:::info[Domain confirmation gate]

By default, when the domain is auto-detected the source is parked in an
`awaiting_confirmation` state instead of immediately running the (potentially
long) extraction. Confirm the proposed packs with
`chaoscypher source confirm <ID>` (or `--all` to confirm every parked source),
or pass `--no-confirm`/`-y` to `source add` to skip the gate and extract with
the detected packs right away. Forcing packs with `--pack` (`generic` included)
also bypasses the gate.

:::

### Resume Processing

If processing was interrupted, you can resume from where it left off.

#### Interactive picker

```bash
chaoscypher source add --resume
```

``` { .text .no-copy }
Select file to resume:

 #  Filename              ID                Status      Chunks
 1  research-paper.pdf    if_a1b2c3d4e5f6   indexed        42
 2  quarterly-report.pdf  if_f6e5d4c3b2a1   pending        --

Enter number to resume (or 'q' to quit):
```

#### Resume a specific file by ID

```bash
chaoscypher source add if_a1b2c3d4e5f6
```

``` { .text .no-copy }
Resuming: research-paper.pdf (if_a1b2c3d4e5f6)

  Extracting entities ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100%
  Committing to graph ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100%
```

The run ends with the same `✓ Complete` panel as a fresh add (below).

### Sample Output

#### Default output (single file)

```bash
chaoscypher source add research-paper.pdf
```

``` { .text .no-copy }
  Uploading  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100%
  Indexing   ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100%
  Extracting ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100%
  Committing ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 100%

╭─────────────── ✓ Complete ───────────────╮
│                                          │
│   File ID         if_a1b2c3d4e5f6        │
│   Domain          scientific             │
│   Chunks          42                     │
│   Entities        84                     │
│   Relationships   112                    │
│   Quality         92/100 (Outstanding)   │
│   Nodes           84                     │
│   Edges           112                    │
│   Duration        142.8s                 │
│                                          │
╰──────────────────────────────────────────╯
```

The panel lists only the rows the run produced (a run without extraction has no entity rows) and adds an LLM block (calls, tokens, cache hits) when the model was called.

#### Quiet output

```bash
chaoscypher source add research-paper.pdf --quiet
```

``` { .text .no-copy }
OK if_a1b2c3d4e5f6
```

#### JSON output

```bash
chaoscypher source add research-paper.pdf --json
```

```json
{
  "file_id": "if_a1b2c3d4e5f6",
  "filename": "research-paper.pdf",
  "success": true,
  "status": "committed",
  "stages_completed": ["upload", "index", "extract", "commit"],
  "stages_skipped": [],
  "chunks_count": 42,
  "tokens_count": 18340,
  "entities_count": 84,
  "relationships_count": 112,
  "nodes_created": 84,
  "edges_created": 112,
  "detected_domain": "scientific",
  "duration_seconds": 142.8,
  "error": null,
  "llm_metrics": {
    "total_calls": 18,
    "successful_calls": 17,
    "failed_calls": 0,
    "retry_calls": 1,
    "retry_rate": 0.056,
    "success_rate": 0.944,
    "total_input_tokens": 52400,
    "total_output_tokens": 14200,
    "total_tokens": 66600,
    "wasted_tokens": 320,
    "estimated_cost_usd": 0.042,
    "model": "llama3.1:8b"
  }
}
```

#### Batch output (multiple files)

```bash
chaoscypher source add doc1.pdf doc2.pdf doc3.pdf
```

``` { .text .no-copy }
╭─ ✓ Batch Complete (3/3) ───────────────────────────╮
│                                                     │
│  #  File       Status   Duration                    │
│  1  doc1.pdf   done       42.3s                     │
│  2  doc2.pdf   done       38.7s                     │
│  3  doc3.pdf   done       51.2s                     │
│                                                     │
│     Total      3 succeeded              132.2s      │
│                                                     │
╰─────────────────────────────────────────────────────╯
```

---

## Import a Docs Site

`source add URL --site` finds the site's pages (its `llms.txt`, its sitemap, or a crawl of its links), says how many it found and how, asks, then imports each page as its own source under one site, a line per page. The `source add` options apply to every page; a site's pages are never parked one by one for domain confirmation, and `--skip-duplicates` does not apply to them (a page already imported elsewhere is still imported as the site's own page; your earlier source is left alone). `--json`, `--verbose` and `--resume` are refused with `--site` (a usage error, exit 2). A site already imported (any spelling of its address) is refused with the `source site refresh` command that checks it. How pages are found, the politeness rules and the limits: [Import a Docs Site](../../user-guide/site-import.md).

```bash
chaoscypher source add https://docs.example.com --site
chaoscypher source add https://docs.example.com/guide/ --site --yes --quick
chaoscypher source add https://docs.example.com --site --exclude https://docs.example.com/blog  # every page but this one
```

```
Example Docs (https://docs.example.com/): 71 pages found by llms.txt.
Import every page as one site? [Y/n]: y
Fetching pages…
Fetched 71 pages: 71 new.
[1/71] OK https://docs.example.com/introduction.md
…
Example Docs: 71 of 71 pages done
```

The `source site` commands manage imported sites. A site is named by its ID, its address or its title.

```bash
chaoscypher source site list                                  # every site and its progress
chaoscypher source site show "Example Docs"                   # one site and its pages
chaoscypher source site refresh https://docs.example.com      # check for updates
chaoscypher source site refresh https://docs.example.com --exclude https://docs.example.com/blog  # leave a page out from now on
chaoscypher source site refresh https://docs.example.com --include-all  # bring every left-out page back
chaoscypher source site delete "Example Docs"                 # keeps its pages as sources
chaoscypher source site delete "Example Docs" --delete-pages  # deletes its pages too
```

`source site refresh` fetches every page again: unchanged pages are left alone, changed pages are re-imported in place, new pages are added, and pages the site no longer lists are marked gone (never deleted). New and changed pages run with the choices the site was imported with; `--quick`/`--full` and `--skip-extract`/`--extract` override that one choice for this check when passed. A refresh resumes an import or check that was cut off part-way, from where it stopped. It refuses while an import or check of the site is still under way (one whose process was killed stops counting after the operations worker's timeout); so does `source site delete`.

The site remembers the pages it leaves out (the ones unticked at import in the web UI or passed to `source add --site --exclude`, and the pages deleted from the site since, with `source delete` or elsewhere): every refresh keeps them out, and `source site show` lists them. `--exclude URL` (repeatable, each a page's full address on the site; anything else is refused) replaces that list from this refresh on; `--include-all` empties it, so every page comes back. A refresh that brings pages back names them ("Bringing back 2 pages: …"; deleted pages are imported again). A page the site gains later is still added. See [Pages left out](../../user-guide/site-import.md#pages-left-out).

```
Checking Example Docs for updates.
Fetching pages…
Checked 71 pages: 1 new, 2 changed, 68 unchanged, 1 gone from the site.
[1/3] OK https://docs.example.com/changelog.md
[2/3] OK https://docs.example.com/install.md
[3/3] OK https://docs.example.com/new-feature.md
Example Docs: 71 of 71 pages done (1 gone from the site)
```

| Command | Options |
|---|---|
| `site list` | `--format table\|json`, `--database` |
| `site show SITE` | `--database` |
| `site refresh SITE` | `--quick/--full`, `--skip-extract/--extract` (default: as imported), `--skip-embeddings`, `--exclude URL` (repeatable; replaces the pages left out), `--include-all` (no page left out; not with `--exclude`), `--database` |
| `site delete SITE` | `--delete-pages`, `--yes`, `--database` |

## List Sources

List all ingested source files with their processing status.

```bash
chaoscypher source list
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--status STATUS` | `-s` | Filter by status (`pending`, `indexing`, `indexed`, `extracted`, `committed`, `error`) |
| `--pending` | `-p` | Show only files not yet committed (excludes committed and errored) |
| `--awaiting` | `-a` | Show only sources awaiting domain confirmation |
| `--tag TAG` | | Only documents carrying this tag; repeat for several. The filter runs before `--limit`. |
| `--match any\|all` | | With several `--tag`: documents carrying any of them (default) or all of them. |
| `--format FORMAT` | `-f` | Output format: `table` (default), `json`, `yaml` |
| `--limit N` | `-n` | Maximum number of files to fetch (default: adapter default, 100) |
| `--database DATABASE` | `-d` | Database name (default: the current database) |

### Sample Table Output

```bash
chaoscypher source list
```

``` { .text .no-copy }
                         Ingested Files
 ID                Filename              Type   Size   Status      Quality  Created
 if_a1b2c3d4e5f6   research-paper.pdf    pdf    2.4 MB committed   92 Outstanding  2026-03-08 14:22
 if_f6e5d4c3b2a1   quarterly-report.pdf  pdf    1.1 MB indexed      -            2026-03-08 15:10
 if_c3d4e5f6a1b2   meeting-notes.md      md     12.3 KB committed  78 Excellent   2026-03-07 09:45

Total: 3 file(s)
```

When any listed document has tags or a summary, the table gains a **Tags** column (comma-separated) and a **Summary** column (cut at 40 characters). The JSON and YAML output always carry `tags` (sorted) and `summary` (`null` when there is none).

### Pending Files

```bash
chaoscypher source list --pending
```

``` { .text .no-copy }
                         Ingested Files
 ID                Filename              Type   Size    Status    Quality  Created
 if_f6e5d4c3b2a1   quarterly-report.pdf  pdf    1.1 MB  indexed    -      2026-03-08 15:10

Total: 1 file(s)

To resume: chaoscypher source add <ID>
Or use:    chaoscypher source add --resume
```

### Sample JSON Output

```bash
chaoscypher source list --format json
```

```json
[
  {
    "id": "if_a1b2c3d4e5f6",
    "filename": "research-paper.pdf",
    "file_type": "application/pdf",
    "file_size": 2457600,
    "status": "committed",
    "cached_quality_grade": 92,
    "cached_quality_label": "Outstanding",
    "created_at": "2026-03-08T14:22:30Z",
    "updated_at": "2026-03-08T14:25:12Z",
    "tags": ["project:alpha", "research"],
    "summary": "A survey of graph-based retrieval methods."
  },
  {
    "id": "if_f6e5d4c3b2a1",
    "filename": "quarterly-report.pdf",
    "file_type": "application/pdf",
    "file_size": 1126400,
    "status": "indexed",
    "cached_quality_grade": null,
    "cached_quality_label": null,
    "created_at": "2026-03-08T15:10:05Z",
    "updated_at": "2026-03-08T15:10:42Z",
    "tags": [],
    "summary": null
  }
]
```

---

## Source Tag

Show, add, remove or replace a document's tags.

```bash
# Print the document's tags
chaoscypher source tag if_a1b2c3d4e5f6

# Add and remove (repeat each option)
chaoscypher source tag if_a1b2c3d4e5f6 --add research --add q3 --remove draft

# Make these the whole set, or remove every tag
chaoscypher source tag if_a1b2c3d4e5f6 --replace research
chaoscypher source tag if_a1b2c3d4e5f6 --clear
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--add TAG` | | Add a tag (repeatable) |
| `--remove TAG` | | Remove a tag (repeatable); one the document lacks is ignored |
| `--replace TAG` | | Make these the document's whole set of tags (repeatable) |
| `--clear` | | Remove every tag from the document |
| `--database DATABASE` | `-d` | Database name (default: the current database) |

Every tag follows the [tag rule](../../user-guide/sources.md#tags), and a document may carry at most 32: `--replace` takes at most 32, and `--add`/`--remove` may not raise the count past 32 (a document already over it from before 0.7.0 can still drop tags). It prints the tags after the change:

``` { .text .no-copy }
Tags of if_a1b2c3d4e5f6: q3, research
```

or `Tags of if_a1b2c3d4e5f6: none`. A refusal prints one `Error:` line and exits 1, changing nothing:

- `--replace` or `--clear` with `--add` or `--remove`: `Error: replace sets the whole list; it cannot be combined with add or remove`
- `--clear` with `--replace`: `Error: --clear cannot be combined with --replace`
- a tag the rule refuses, a `--replace` list over 32 tags, or an `--add`/`--remove` that would raise the count past 32, with the rule's message.

---

## Source Summarize

Write each document's one-line summary with the configured model. Use it to fill in summaries for documents added before 0.7.0, while `source_processing.import_summaries` was off, or while no model was configured.

```bash
# Only documents that have no summary yet
chaoscypher source summarize --missing

# Every document
chaoscypher source summarize
```

:::warning[Without `--missing`, every summary is rewritten]

Without `--missing`, `source summarize` rewrites **every** document's summary, including the ones you typed yourself. Use `--missing` to keep them.

:::

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--missing` | | Only documents that have no summary yet |
| `--database DATABASE` | `-d` | Database name (default: the current database) |

It covers every indexed document (memories excluded), oldest first, with one model call each, limited to `source_processing.import_summary_timeout_seconds` and never retried; a failed call leaves that document's summary as it was. It runs whatever `source_processing.import_summaries` says. It ends with one line:

``` { .text .no-copy }
Summaries: 12 written, 1 failed, 0 skipped.
```

With no model configured it writes nothing, prints `Error: no language model is configured, so no summaries can be written. Run "chaoscypher setup" or set llm.chat_provider.` and exits 1.

---

## Get Source Details

Display detailed information about a specific source file.

```bash
chaoscypher source get SOURCE_ID
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--database DATABASE` | `-d` | Database name (default: the current database) |

### Sample Output

```bash
chaoscypher source get if_a1b2c3d4e5f6
```

``` { .text .no-copy }
╭──────── Source File ────────╮
│ research-paper.pdf          │
│ ID: if_a1b2c3d4e5f6        │
╰─────────────────────────────╯
 Status              committed
 File Type           application/pdf
 File Size           2,457,600 bytes (2.4 MB)
 File Path           /data/databases/default/staging/research-paper.pdf
 Created             2026-03-08 14:22:30
 Updated             2026-03-08 14:25:12
 Extraction Depth    full
 Domain              scientific (auto-detected)
 Extract Entities    Yes

Quality Score:
 Grade               92/100 (Outstanding)
 Entity Quality      88/100
 Relationship Quality 94/100
 Topology Score      91/100

Indexing Stats:
  Chunks: 42
  Content: 184,320 chars
```

---

## Extract (standalone)

Run entity/relationship extraction on a source that has already been indexed
(for example, one added with `--index-only`). The source must be in `indexed`
status, or in `committed` status when `--force` is given.

```bash
chaoscypher source extract SOURCE_ID
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--depth {quick,full}` | | Extraction depth: `quick` (fast sample) or `full` (all chunks). Default: the source's stored depth. |
| `--pack PACK` | | Force the packs to extract with; repeat for several (`--domain` is an alias). `auto` clears a forced choice; `generic` is the floor alone. Default: keep the source's choice. |
| `--filtering-mode MODE` | | Extraction filtering mode preset (overrides the domain default). |
| `--force` | | Re-extract a committed source. Deletes existing graph nodes and edges before re-running extraction. |
| `--yes` | `-y` | Skip the destructive-action confirmation prompt (use with `--force`). |
| `--database DATABASE` | `-d` | Target database (default: the current database). |
| `--quiet` | `-q` | Minimal output. |

```bash
# Re-extract a committed source (deletes graph artifacts), no prompt
chaoscypher source extract if_abc123 --force --yes
```

---

## Confirm a Parked Source

When a source is added with auto-detection and the [domain confirmation
gate](#extraction-domains) is active, it is parked at `awaiting_confirmation`
with a stored detection proposal. Confirm the recommended domain (or override
it), flip the source back to `indexed`, and run extraction:

```bash
# Accept the recommended domain
chaoscypher source confirm if_abc123

# Override the proposed packs
chaoscypher source confirm if_abc123 --pack legal

# Confirm every parked source non-interactively
chaoscypher source confirm --all --yes
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--all` | | Confirm every parked source. |
| `--pack PACK` | | Override the proposed packs; repeat for several (`--domain` is an alias). Default: accept the proposal. |
| `--depth {quick,full}` | | Extraction depth (default: the source's stored depth). |
| `--filtering-mode MODE` | | Extraction filtering mode preset (overrides the domain default). |
| `--yes` | `-y` | Accept the recommended domain without prompting (required when not a TTY). |
| `--database DATABASE` | `-d` | Target database (default: the current database). |
| `--quiet` | `-q` | Minimal output. |

List parked sources with `chaoscypher source list --awaiting`.

---

## Delete a Source

Remove a source file record and its associated data.

```bash
chaoscypher source delete FILE_ID
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--force` | `-f` | Skip confirmation prompt |
| `--database DATABASE` | `-d` | Database name (default: the current database) |

### Sample Output

```bash
chaoscypher source delete if_a1b2c3d4e5f6
```

``` { .text .no-copy }
File to delete:
  ID: if_a1b2c3d4e5f6
  Filename: research-paper.pdf
  Status: committed

Are you sure you want to delete this file? [y/N]: y
✓ File deleted successfully
```

Skip the confirmation prompt with `--force`:

```bash
chaoscypher source delete if_a1b2c3d4e5f6 --force
```

``` { .text .no-copy }
File to delete:
  ID: if_a1b2c3d4e5f6
  Filename: research-paper.pdf
  Status: committed
✓ File deleted successfully
```

---

## Search

Search across all indexed sources using keyword, semantic, or hybrid search.

```bash
chaoscypher source search "machine learning algorithms"
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--mode MODE` | `-m` | Search mode: `hybrid` (default), `keyword` (fast), `semantic` (vector only) |
| `--tag TAG` | | Only documents carrying this tag; repeat for several. The scope applies inside the search, before `--limit`; a tag no document carries returns nothing. |
| `--match any\|all` | | With several `--tag`: documents carrying any of them (default) or all of them. |
| `--limit N` | `-l` | Maximum results (default: `20`, configurable via `settings.cli.search_default_limit`) |
| `--format FORMAT` | `-f` | Output format: `table` (default), `json` |
| `--database DATABASE` | `-d` | Database name (default: the current database) |

### Search Modes

| Mode | Description | Embeddings Required |
|------|-------------|:-------------------:|
| `hybrid` | Semantic + keyword combined (most robust) | No — with vector search off (`search.enable_vector_search: false`) the keyword arm runs alone |
| `keyword` | Fast full-text search | No |
| `semantic` | Pure vector similarity | Yes |

Semantic and hybrid modes use the configured embedding provider — by default the local CPU sentence-transformers provider, which needs no LLM and no API key. Hybrid mode internally falls back to keyword-only results for very short queries (fewer than 3 characters) and runs its keyword arm alone when vector search is off; semantic mode returns vector results only and is refused when vector search is off.

### Sample Table Output

```bash
chaoscypher source search "neural network architecture"
```

``` { .text .no-copy }
Searching: neural network architecture (hybrid mode)
          Search Results (5 found)
 Score   Label                                       Template      ID
 0.923   Convolutional Neural Network                Concept       n_a1b2c3d4e5f6g7...
 0.891   Transformer Architecture                    Concept       n_h8i9j0k1l2m3n4...
 0.845   Deep learning uses multiple layer...        chunk #3      chunk:abc123-def4...
 0.812   Recurrent Neural Network                    Model         n_o5p6q7r8s9t0u1...
 0.778   Attention mechanism enables the m...        chunk #7      chunk:567890-abcd...
```

### Sample JSON Output

```bash
chaoscypher source search "neural networks" --format json
```

```json
[
  {
    "id": "n_a1b2c3d4e5f6g7h8",
    "label": "Convolutional Neural Network",
    "template_id": "Concept",
    "score": 0.923,
    "properties": {
      "description": "A class of deep neural networks commonly applied to visual imagery."
    },
    "result_type": "node"
  },
  {
    "id": "chunk:abc123-def456",
    "label": "Deep learning uses multiple layers of nonlinear processing units for feature...",
    "template_id": "chunk #3",
    "score": 0.845,
    "properties": {
      "source_id": "if_a1b2c3d4e5f6"
    },
    "result_type": "chunk"
  }
]
```

---

## Rebuild Search Indexes

Rebuild search indexes with auto-detection of whether embeddings need regeneration. If the embedding model or dimensions have changed since the indexes were last built, all embeddings are regenerated. Otherwise, the keyword and vector indexes are rebuilt from the stored embeddings (fast, no model call). When a re-embed is needed but vector search is off, the command prints the vector-search-off error and exits 1.

```bash
chaoscypher source rebuild-search
```

### Options

| Option | Short | Description |
|--------|-------|-------------|
| `--database DATABASE` | `-d` | Database name (default: the current database) |
| `--embed-missing` | | Embed only the chunks, nodes and templates that have no vector yet (written while vector search was off), and nothing else. Refused while vector search is off, and after an embedding model change (run the command without it first). |

### Sample Output

```bash
chaoscypher source rebuild-search
```

``` { .text .no-copy }
Rebuilding search indexes from stored embeddings...
Search indexes rebuilt successfully.
  Nodes indexed: 1500
  Nodes with embeddings: 1500
  Chunks indexed: 3400
```

When the embedding model or dimensions have changed, all embeddings are regenerated first:

``` { .text .no-copy }
Embedding mismatch detected. Regenerating all embeddings with current model...
Search indexes rebuilt successfully.
  Sources re-embedded: 12
  Nodes indexed: 1500
  Nodes with embeddings: 1500
  Chunks indexed: 3400
```

After a period with vector search off, `--embed-missing` gives the chunks, nodes and templates written then their vectors:

```bash
chaoscypher source rebuild-search --embed-missing
```

``` { .text .no-copy }
Embedding what has no vector yet...
  Chunks embedded: 2
  Nodes embedded: 1
  Templates embedded: 6
```

A text longer than the embedding model may read gets no vector. The command names each one, with its length and the reason, and embeds the rest. Search finds such a text by its words, not by meaning.

On failure, the command prints `Rebuild failed: <message>` and exits non-zero.

---

## Quality

Evaluate extraction quality for sources. See [Quality](quality.md) for the full reference.
