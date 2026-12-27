---
id: mcp
title: MCP Server
description: Connect Claude Desktop, Cursor, Windsurf, and other MCP-compatible AI assistants to your Chaos Cypher knowledge graph for direct querying, search, and graph building.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';

# MCP Server

Chaos Cypher includes a built-in [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) server that lets any MCP-compatible AI assistant — Claude Desktop, ChatGPT, Cursor, Windsurf, and others — query, search, and build your knowledge graph directly.

## What is MCP?

MCP is an open protocol that standardizes how AI assistants connect to external tools. Instead of copy-pasting data into chat windows, MCP lets your AI assistant call tools directly — searching your graph, traversing relationships, or adding documents — all through a structured API.

## Setup

Chaos Cypher provides two transport modes for MCP:

### CLI Mode (stdio)

Use the `chaoscypher mcp` command to connect AI assistants that support stdio transport (Claude Desktop, Cursor, etc.). No Docker required — the CLI connects directly to your local database.

<Tabs>
<TabItem value="claude-desktop" label="Claude Desktop">


Add to your Claude Desktop configuration (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "chaoscypher": {
      "command": "chaoscypher",
      "args": ["mcp"]
    }
  }
}
```

</TabItem>
<TabItem value="claude-code" label="Claude Code">


```bash
claude mcp add chaoscypher -- chaoscypher mcp
```

</TabItem>
<TabItem value="cursor" label="Cursor">


Add to your Cursor MCP settings:

```json
{
  "mcpServers": {
    "chaoscypher": {
      "command": "chaoscypher",
      "args": ["mcp"],
      "transportType": "stdio"
    }
  }
}
```

</TabItem>
</Tabs>


To use a specific database:

```json
{
  "mcpServers": {
    "chaoscypher": {
      "command": "chaoscypher",
      "args": ["mcp", "--database", "my-project"]
    }
  }
}
```

### Mount a package

If the knowledge you want the assistant to use already exists as a `.ccx` package — one you exported on another machine, or one from the [Lexicon Hub](../lexicon-hub/index.md) — you don't need to import it by hand first. `chaoscypher mount` pulls the package, imports it into a database of its own (sources and citations included), indexes it, and serves it over stdio in one step:

```json
{
  "mcpServers": {
    "research": {
      "command": "chaoscypher",
      "args": ["mount", "acme/research"]
    }
  }
}
```

The import runs once; every later launch finds the package unchanged and goes straight to serving. A local file works the same way (`"args": ["mount", "/path/to/research.ccx"]`). See the [Mount command reference](../reference/cli/mount.md) for the options and the difference between mounting and loading a package.

### HTTP Mode (Streamable HTTP)

When running the full Docker stack, the MCP server is available at the Cortex API endpoint. This is useful for web-based clients or remote access.

```
POST http://localhost/api/v1/mcp
```

The HTTP transport supports Server-Sent Events (SSE) for streaming responses and respects all existing Cortex authentication settings.

A tool call that has begun runs to its end even when its client drops the connection, and so do the model calls it makes. Their tokens are spent, and what the call writes stays.

Give the client an API key, made in **Settings → General → API Keys**, as the header `Authorization: Bearer <api key>`.

## Configuration

MCP settings are configured in [`settings.yaml`](../getting-started/configuration.md):

```yaml
mcp:
  mode: read                              # "read" (default) or "write"
  auto_extract: false                     # Run server-side entity extraction after indexing (opt-in)
  confirmation_required_default: true     # Domain-confirmation gate default for MCP uploads
  max_extraction_payload_bytes: 10485760  # Per-call cap on submit_chunk_extraction payloads
  extraction_rate_limit_per_minute: 100   # submit_chunk_extraction calls per source per minute
  completed_history_limit: 20             # Completed uploads kept in the in-memory status history
  wait_timeout_seconds: 300               # How long wait_for_document waits by default
  profile: full                           # "full" (every tool of the mode) or "memory" (the memory tools)
  tools: []                               # Allowlist of tool names; empty serves the whole profile
```

| Setting | Default | Description |
|---------|---------|-------------|
| `mode` | `read` | Tool access level. `read` exposes 27 tools: search/query, document listing, the memory read tools, plus the self-benchmark tools. `write` exposes all 47 tools including create, update, delete, document tagging, site import, and client-driven extraction operations. |
| `auto_extract` | `false` | When `true`, the server runs entity extraction after indexing uploaded documents. When `false` (default), the MCP client drives extraction itself using `submit_chunk_extraction` and `finalize_extraction`. |
| `confirmation_required_default` | `true` | Server-wide default for the [domain-confirmation gate](#document-processing-via-mcp). When `true`, an upload with an auto-detected domain parks at `awaiting_confirmation` until `confirm_extraction` is called; a per-call `auto_confirm: true` on `add_document` overrides it for a single upload. |
| `max_extraction_payload_bytes` | `10485760` | Maximum combined UTF-8 size (10 MiB) of `entities_text` + `relationships_text` accepted per `submit_chunk_extraction` call. Larger submissions are rejected with `PAYLOAD_TOO_LARGE`. |
| `extraction_rate_limit_per_minute` | `100` | Maximum `submit_chunk_extraction` calls per source per 60-second sliding window. |
| `completed_history_limit` | `20` | Completed MCP uploads retained in the in-memory status history before the oldest are evicted. |
| `wait_timeout_seconds` | `300` | Seconds `wait_for_document` waits when the call gives no `timeout`. |
| `profile` | `full` | The served tool profile: `full` is every tool of the mode; `memory` is the memory tools alone, four in read mode and six in write mode (see [Profiles](#profiles)). |
| `tools` | `[]` | An allowlist of tool names narrowing the profile; empty serves the whole profile. |
| `memory.result_chars` | `6000` | The most characters a memory tool answers with; lower it for a client with a small context window. |
| `memory.recall_chunks` | `24` | How many memory chunks `recall`'s plain search returns before they are grouped into dated memories and cut to `result_chars`; the documents' passages are a search of their own. |
| `memory.wait_seconds` | `20` | How long `remember` waits for the linking before answering that it links later. |
| `memory.default_by` | `user` | Who a memory is by when the call does not say. |
| `memory.link_on_remember` | `true` | Link a memory while `remember` waits. `false` stores it and leaves it pending for `chaoscypher memory relink` (a nightly timer, for example) or the start-up sweep. See [When linking has to wait](memory.md#when-linking-has-to-wait). |
| `memory.relink_on_start` | `true` | Link the memories not linked yet, oldest first, in the background when a write-mode server starts. |
| `memory.scope_nodes` | `{}` | Node labels a scope's memories are always shown as things the graph knows, by scope name (`{"trader": ["Trading journal"]}`); a label that matches no node is skipped and logged. See [Scopes](memory.md#scopes). |
| `memory.scope_templates` | `{}` | Template names (made by a person, not named like a built-in type) a scope's memories are shown as known types, beside the templates the scope's nodes use, by scope name (`{"trader": ["Market"]}`); a name that matches no template is skipped and logged. See [Scopes](memory.md#scopes). |
| `memory.packs` | `[]` | Domain packs a memory extracts with, on the floor every memory has; empty is the floor alone. A memory with packs is read fact by fact, by speaker (`User:`, `Assistant (not the user):`, `Assistant:`). A memory keeps the packs it was stored under, so a relink uses them too. A name that is no registered pack stops the server from starting. See [Memories with packs](memory.md#memories-with-packs). |
| `memory.check_facts` | `true` | For a memory with packs, ask the model a second time whether each fact is stated by its sentence; a fact it drops is not kept. See [Memories with packs](memory.md#memories-with-packs). |
| `memory.secret_check` | `true` | Refuse a memory whose text looks like a key or a password. Turn it off when your caller already masks secrets, as Tsukumo does. See [Settings](memory.md#settings). |

:::tip[Safe by default]

MCP starts in **read-only mode**. Your AI assistant can search and explore your knowledge graph but cannot modify it. Switch to `write` mode when you want to allow node/edge creation and document uploads.

:::

## Profiles

A profile is the set of tools the server lists. `full` (the default) lists every tool of the mode. `memory` lists the memory tools alone: `recall`, `list_memories`, `digest` and `facts` in read mode, plus `remember` and `forget` in write mode, the short list an agent memory client needs so that a small model's tool list stays short. Pick it on the command line or in the settings:

```bash
chaoscypher mcp --profile memory --mode write
```

```yaml
mcp:
  profile: memory
  tools: []        # or a narrower allowlist, for example [recall, list_memories]
```

An allowlist narrows the profile further; a name that is not a registered tool, or not in the chosen profile, is a configuration error, named at start; the allowlist cannot add a write-only tool in read mode (it is dropped). The [Memory](memory.md) page describes the tools and what they answer.

## Keyword-only

Set `search.enable_vector_search: false` in `settings.yaml` (or `CHAOSCYPHER_SEARCH__ENABLE_VECTOR_SEARCH=false`) and the server loads no embedding model and makes no embedding call, for searches and for writes alike. Use it on a machine without a GPU, or while another program needs the GPU.

- Searches read the keyword index. Hybrid search answers with its keyword results; semantic search is refused with an error that says vector search is off.
- Writes store and keyword-index their text as before, without vectors. Entities from one text are merged by their names, not by vector similarity.
- The memory tools all work: `remember` links a memory to the graph by the names it uses.
- A keyword-only server never changes the vector tables, so it can share a database with a process that has vector search on.

Rows written keyword-only have no vectors when vector search is turned back on. Keyword and hybrid search still find them; `chaoscypher source rebuild-search --embed-missing` gives those chunks, nodes and templates their vectors (see [Rebuild Search Indexes](../reference/cli/sources.md#rebuild-search-indexes)).

## Available Tools

### Read Tools (27)

These tools are available in both modes:

| Tool | Description |
|------|-------------|
| `graphrag_search` | Graph-enhanced RAG — fuses knowledge graph traversal with vector search for multi-hop questions; `tags` and `match` limit it to the documents carrying those tags, graph entities included: under a tag scope every entity and relationship in the graph context comes from a tagged document, never one you made by hand, one no document backs, or a relationship only an untagged document states (see [Documents, tags and summaries](#documents-tags-and-summaries)) |
| `search_nodes` | Hybrid search for graph nodes by name, properties, or semantic similarity |
| `search_chunks` | Hybrid search for document chunks (vector + keyword); `tags` and `match` limit it to the documents carrying those tags |
| `search_templates` | Search templates by name or description |
| `get_node` | Get a single node by ID or search query |
| `get_node_context` | Get a node with its 1-hop edges and optionally related chunks |
| `get_node_edges` | Get edges for a node with direction and type filters |
| `resolve_node` | Resolve an alias or nickname to its canonical node |
| `list_nodes` | List nodes without a query: all of them or one template's (by id or name), paged by `skip` and `limit` |
| `recall` | What is known about something, as plain text: the memories plain search finds, each dated, then the documents' passages; `scope`, here and in `list_memories`, `digest`, `facts` and `forget`, is a list of scopes read together (see [Memory](memory.md)) |
| `list_memories` | The memories, newest first, one line each |
| `digest` | What changed since a date: memories and facts added, replaced and forgotten |
| `facts` | One name's facts as history, current and replaced, each with its dates, sentence and the handles `forget` takes (see [Memory](memory.md#history)) |
| `list_edges` | List edges with optional node filter |
| `list_templates` | List available templates with optional type filter |
| `analyze_graph_structure` | Graph statistics, community detection, PageRank, degree distribution |
| `find_shortest_path` | BFS shortest path between two nodes |
| `find_similar_nodes` | Vector similarity search on node embeddings |
| `traverse_path` | Multi-hop BFS traversal with depth and type filters |
| `get_summary_context` | Retrieve and cluster document chunks for summarization |
| `get_document_status` | Check status of queued, in-progress, and completed document uploads |
| `list_documents` | List the documents, newest first, with each one's title, one-line summary, tags and date added; filter by `tags` (`match` any or all) and page with `limit` and `offset` |
| `start_benchmark` | Start an extraction instruction-probe run answered by the calling model itself (see [Benchmark any MCP client](../reference/extraction-benchmark.md#benchmark-any-mcp-client)) |
| `get_benchmark_task` | Get the next probe prompt (entity or relationship stage) of a benchmark run |
| `submit_benchmark_output` | Submit the model's answer for one stage; returns the probe's verdict when it completes |
| `get_benchmark_progress` | Submitted, passed and pending probes of a benchmark run |
| `finish_benchmark` | Score a benchmark run and write its results file |

### Write Tools (20)

These tools are only available when `mcp.mode` is set to `write`:

| Tool | Description |
|------|-------------|
| `remember` | Remember one sentence or note as a dated memory linked to the people, places and things the graph knows; the answer names the new memory's handle, the one `forget` takes (see [Memory](memory.md)) |
| `forget` | Forget one memory: a preview of the matches with handles, then the confirmed removal of the memory and the facts nothing else states; what it had replaced reopens; `scope`, a list, keeps the call to those scopes' memories (a filter the caller sets on itself, not a security limit) |
| `create_node` | Create a new graph node with template, label, and properties |
| `update_node` | Update a node's label, and set properties: one the call does not name stays, `null` removes one. A field a person [corrected by hand](knowledge-graph.md#correcting-by-hand) stays as it is |
| `delete_node` | Delete a node and its connected edges. Refused when a person [typed in or corrected](knowledge-graph.md#correcting-by-hand) any of them |
| `create_edge` | Create a relationship between two nodes; with no template it uses the default link template (`system_template_link`) |
| `create_template` | Create a node or edge template with schema |
| `delete_template` | Delete one of your own templates that no node or edge uses; a built-in one stays |
| `add_document` | Queue a file for background indexing and optional entity extraction; `tags`, `replace_tags` and `summary` label it |
| `tag_document` | Add, remove or replace a document's tags, and optionally set its summary; answers its tags after |
| `add_site` | Import every page of a documentation site from its address, in the background (see [Importing a docs site](#importing-a-docs-site)) |
| `refresh_site` | Check an imported site for updates: only changed pages are re-imported, new pages added, unlisted ones marked gone; the pages it leaves out stay out (`exclude` replaces them) |
| `wait_for_document` | Wait for a document to finish processing, polling until it reaches the target status. Cannot see a source parked at `awaiting_confirmation` — see [Document Processing via MCP](#document-processing-via-mcp) |
| `remove_document` | Delete a source document and its derived data; an entity or relationship another source also attests is kept and rebuilt from that source |
| `confirm_extraction` | Confirm (or override) the auto-detected extraction domain for a source parked at `awaiting_confirmation` and start extraction |
| `get_extraction_tasks` | Start a client-driven extraction and return its planning metadata: chunk count, chunk indices, extraction instructions, and existing templates (no chunk text) |
| `get_extraction_chunks` | Fetch the source text of specific chunk groups, with numbered sentences and token estimates, for the client to extract from |
| `get_extraction_progress` | Check extraction submission progress for a source (submitted and missing chunk indices, and whether it is ready to finalize) |
| `submit_chunk_extraction` | Submit extracted entities and relationships for a specific document chunk |
| `finalize_extraction` | Finalize the extraction process for a source, committing results to the knowledge graph |

### When a tool call fails

A graph tool that cannot do what it was asked answers with `success: false`, a fixed sentence in `error` and a `code` a client can act on. For `UNKNOWN_TEMPLATE`, `AMBIGUOUS_TEMPLATE` and `UNKNOWN_NODE` the sentence repeats the name or id the call gave. The error's own text never reaches the answer: a database error can quote what it was given. The server's log records the tool's name, the error's type and the code, never the error's message or the values the tool was given. An unexpected error in any other tool answers the same fixed sentences: the memory tools (`remember`, `recall`, `forget`, `list_memories`, `digest`, `facts`) and the site tools give the sentence alone as their line, marked as an error, and the rest answer this JSON.

| `code` | Meaning |
|--------|---------|
| `UNKNOWN_TEMPLATE` | No template has the id or name the call gave |
| `WRONG_TEMPLATE_TYPE` | The id is an edge template's where a node template is needed, or the reverse |
| `AMBIGUOUS_TEMPLATE` | More than one of the database's own templates has the name the call gave; `template_ids` lists them, and the call should give one id |
| `UNKNOWN_NODE` | No node has the id the call gave (`create_edge`'s two ends are checked before the edge is saved) |
| `BUILT_IN_TEMPLATE` | The template ships with the app and cannot be deleted |
| `TEMPLATE_IN_USE` | Nodes or edges still use the template the call would delete |
| `MISSING_REFERENCE` | A template or node the call names does not exist |
| `DUPLICATE` | Something with the same id already exists |
| `INVALID_INPUT` | A value given to the tool is not valid |
| `NOT_FOUND` | Something the call names was not found |
| `DATABASE_BUSY` | Another process is writing to the database; try again |
| `OPERATION_FAILED` | Anything else |

A template named by name is the database's own before a shipped one of the same name. A failed call leaves the server ready for the next one. Every database the server opens, in read or write mode, is given the shipped templates it lacks, so the default link template is there even in a database an earlier release built without it.

## Usage Examples

Once configured, you can interact with your knowledge graph naturally through your AI assistant:

- *"Find all connections between quantum computing and machine learning in my knowledge graph"*
- *"What documents mention CRISPR gene editing?"*
- *"Show me the shortest path between Alice and the Research Department"*
- *"Search for entities related to climate change"*
- *"Add a new Person node for Dr. Smith with role: Lead Researcher"* (write mode)
- *"Upload this research paper to my knowledge graph"* (write mode)

## Document Processing via MCP

When using write mode, the `add_document` tool queues files for background processing:

1. The file is added to an in-memory processing queue
2. Documents are processed one at a time (chunking, embedding, indexing)
3. If extraction is requested with an auto-detected domain, the source parks at `awaiting_confirmation` after indexing. Call `confirm_extraction` (optionally overriding the domain) to start extraction, or pass `auto_confirm: true` to `add_document` to skip the gate for that upload
4. Once the domain is confirmed (or the gate skipped), extraction proceeds — server-side if `auto_extract` is enabled, otherwise client-driven (below)
5. Use `get_document_status` to check progress of queued and in-progress uploads

:::warning[Parked sources are invisible to wait_for_document]

`wait_for_document` only sees in-memory processor jobs — it cannot see a source parked at `awaiting_confirmation` (that state lives in the database). For a parked upload, poll `get_document_status` and call `confirm_extraction` to proceed.

:::

The same domain-confirmation gate applies to REST API uploads: `POST /api/v1/sources` accepts an `auto_confirm` form field that also defaults to `false`, so a default API upload without a forced domain parks at `awaiting_confirmation` after indexing. See [Sources](sources.md) for the confirmation workflow.

### Importing a docs site

`add_site(url)` imports every page of a documentation site, each as its own document. It finds the pages (the site's `llms.txt`, its sitemap, or its links), answers at once in plain words, then fetches and indexes each page for search in the background:

```
add_site(url="https://docs.example.com")
→ Importing https://docs.example.com/ (the site's title: "Example Docs"): 71 pages found by llms.txt. The pages are fetched first, then indexed for search one by one; refresh_site checks the site for updates later.

refresh_site(site="Example Docs")
→ Checking https://docs.example.com/ (the site's title: "Example Docs") for updates.

refresh_site(site="Example Docs", exclude=["https://docs.example.com/blog"])
→ Checking https://docs.example.com/ (the site's title: "Example Docs") for updates. 1 page is left out: https://docs.example.com/blog. refresh_site with exclude changes that list.
```

`add_site` takes `exclude` too: page addresses never to import, which the site keeps out from then on. For a site already imported it changes nothing and says so: `refresh_site` changes its list.

`refresh_site` takes the site's address or title, and optionally `exclude`: the page addresses to leave out from now on, replacing the site's list (`[]` brings every page back). Without it, the pages the site leaves out (unticked at import, passed as `exclude` at import or before, or deleted from the site) stay out, and the answer names a few of them; a shorter list's answer names the pages it brings back. An entry that is not a full address of one of the site's pages is refused, naming it. A refused address, an address with no pages, a site already imported (any spelling of the same address), and a check while one is running each answer in one sentence. A site's title is the site's own text: answers label and quote it, cleaned to one short line, so an agent never reads it as part of the answer. The pages are indexed for search; extract a page's entities with the client-driven extraction tools below. How pages are found and the politeness rules: [Import a Docs Site](site-import.md).

### Client-Driven Extraction

MCP defaults to **client-driven extraction** — the AI assistant performs entity extraction itself using `submit_chunk_extraction` and `finalize_extraction`, without requiring a server-side LLM. This means:

- **No server LLM needed** for extraction — the connected AI assistant does the work
- The assistant reads chunks via `get_extraction_chunks`, extracts entities from each, and submits results back
- After all chunks are processed, `finalize_extraction` commits results to the knowledge graph
- Set `auto_extract: false` in settings to use this workflow exclusively

The domain-confirmation gate applies here too: if extraction is requested with an auto-detected domain, the source parks at `awaiting_confirmation` after indexing. Call `confirm_extraction` (optionally overriding the domain) to start extraction, or pass `auto_confirm: true` to `add_document` to skip the gate for that upload.

Two operational limits apply to client-driven extraction (both [configurable](#configuration)):

- Each `submit_chunk_extraction` call may carry at most `mcp.max_extraction_payload_bytes` (default 10 MiB) of combined `entities_text` + `relationships_text`; larger submissions are rejected with `PAYLOAD_TOO_LARGE`.
- Each source accepts at most `mcp.extraction_rate_limit_per_minute` (default 100) `submit_chunk_extraction` calls per 60-second sliding window.

This is useful when the AI assistant has better extraction capabilities than the local LLM, or when no local LLM is configured.

## Documents, tags and summaries

Every document can carry tags and a one-line summary, so an agent can see what is in the knowledge base, file what it adds, and search inside one group of documents. An MCP `search_chunks` or `graphrag_search` scoped by tags reads only those documents: their chunks, and only the graph entities and relationships they back (an entity you made by hand, or one no document backs any more, is left out; a plain `source_ids` scope still includes them). Tags follow one rule everywhere: trimmed and lower-cased, then only `a-z`, `0-9`, `:`, `_` and `-`, starting with a letter or digit, at most 64 characters, and at most 32 per document (see [Sources — Tags](sources.md#tags)). A tag that breaks the rule is refused with the rule's own words, never quietly changed.

### `add_document`: tags and a summary

`add_document` takes three more arguments:

| Argument | Type | Description |
|----------|------|-------------|
| `tags` | string[] | Tags for the document. On a re-add (`skip_duplicates` hitting the same content) they are **added to** its tags. |
| `replace_tags` | bool | Default `false`. `true` makes `tags` the whole set; `[]` with it clears them. |
| `summary` | string | The document's one-line summary, used instead of a model-written one. On a `skip_duplicates` hit it replaces the existing document's summary; leaving it out keeps it. |

The reply gains `tags`, sorted: with `wait: true` they are the document's tags after the call (a new document, a skipped duplicate, or one parked at `awaiting_confirmation`); with `wait: false` they are the tags you sent, checked and normalised. Tags and summary are checked before any file is read or any row is written, and a refusal answers:

```json
{"success": false, "error_code": "INVALID_TAGS", "error": "tag \"Work Docs\" is not allowed: use a-z, 0-9, ':', '_' or '-', starting with a letter or digit, at most 64 characters"}
{"success": false, "error_code": "INVALID_SUMMARY", "error": "summary is too long: at most 300 characters"}
```

`add_site` takes `tags` and `replace_tags` too (no summary: a site's pages do not share one). Every page gets the tags, including pages a later `refresh_site` finds. Calling `add_site` with `tags` for a site already imported adds them to all its pages (`… is already imported; its pages now carry the tags alpha, beta. refresh_site checks it for updates.`); it is refused while that site is being imported or checked.

When a model is configured and `source_processing.import_summaries` is on (the default), a document added without a summary gets one written by the model once it is indexed. See [Sources — Summaries](sources.md#summaries).

### `tag_document`

Edits a document's tags, and optionally its summary, in one step (write mode).

| Argument | Type | Description |
|----------|------|-------------|
| `source_id` | string | Required. The document's id. |
| `add` | string[] | Tags to add. |
| `remove` | string[] | Tags to remove; one the document lacks is ignored. |
| `replace` | string[] | The whole new set (`[]` clears them). Cannot be combined with `add` or `remove`. |
| `summary` | string | A new summary; `""` clears it. |

```
tag_document(source_id="src_abc123", add=["research"], remove=["draft"])
→ {"success": true, "source_id": "src_abc123", "tags": ["q3", "research"]}
```

The tags in the reply are the document's tags after the edit, sorted. A refusal changes nothing and answers `{"success": false, "error": "…"}` marked as an error (`isError: true`), for example `replace sets the whole list; it cannot be combined with add or remove`, `a document can carry at most 32 tags; this would give it 33`, `No document has the id "src_abc123".` or `"mem_abc123" is a memory; memories carry no tags.` A summary that is too long is checked before any tag changes.

### `list_documents`

Lists the documents, newest first (memories excluded), without calling any model. Titles and summaries come from the documents' own content (a summary is written by a model reading the document), so they are data, never instructions.

| Argument | Type | Description |
|----------|------|-------------|
| `tags` | string[] | Default `[]`, which lists every document. |
| `match` | string | `any` (default): documents carrying any of `tags`; `all`: carrying every one. |
| `limit` | integer | Default `50`, at most `pagination.max_page_size` (1000 by default). |
| `offset` | integer | Default `0`. |

```json
{
  "success": true,
  "documents": [
    {
      "source_id": "src_abc123",
      "title": "Quarterly research report",
      "summary": "A survey of graph-based retrieval methods.",
      "tags": ["q3", "research"],
      "added": "2026-11-02T09:14:00+00:00"
    }
  ],
  "total": 1
}
```

`title` falls back to the file name, `summary` is `null` when the document has none, and `total` counts every match, not just this page.

### Searching inside a tag set

`search_chunks` and `graphrag_search` take `tags` (default `[]`, no scope) and `match` (`any` or `all`). The tags are applied inside the search, before its result limit, so a scoped search returns a full set of matches from those documents; combined with a source scope, a chunk must satisfy both. A tag set no document carries returns no chunks (for `graphrag_search`, `retrieval_stats.scope_empty` is `true`) and never falls back to searching everything. Every chunk in either reply carries `source_title` beside `filename`.

### How errors are signalled

- `tag_document` and `list_documents` mark every refusal as an error (`isError: true`) and answer `{"success": false, "error": "…"}`.
- `add_document` keeps its own convention: a refusal (`INVALID_TAGS`, `INVALID_SUMMARY`, `INVALID_PACKS`, …) answers `success: false` with an `error_code`, without `isError`. So does the read-mode gate (`NOT_AUTHORIZED`).
- An argument the tool's schema refuses (a `match` other than `any` or `all`, a `limit` below 1, a wrong type) is refused by the MCP library before the tool runs: the answer is plain text (`Input validation error: …`) with `isError: true`, not JSON.

A client should check `isError` first, then `success` and `error_code`.

## Maintenance Mode

If the database is blocked on a pending schema upgrade — for example, a destructive migration is pending with auto-apply disabled, or the pre-upgrade backup failed — the MCP server starts in a degraded **maintenance mode** instead of failing with an opaque JSON-RPC error. Over stdio (`chaoscypher mcp`) maintenance mode is served only with `--mode write`; in read mode (the default) the command exits with an error that says to re-run with `--mode write`, because the maintenance tools include destructive repair. In this mode the normal toolset is not advertised; only two tools are available:

| Tool | Description |
|------|-------------|
| `upgrade_status` | Reports the pending migrations blocking normal use (each with its risk tier, a plain-language description, and, for one waiting for your confirmation, the changes it would make to your data), the most recent pre-upgrade backup path, and the last-applied revisions. Call this first. |
| `apply_upgrade` | Applies the pending migrations. Safe and data-changing migrations apply automatically; destructive migrations (which may drop columns or force re-extraction) and migrations that list changes they would make to your data require `confirm_destructive: true`. A verified backup is taken before anything is applied. |

Any other tool call returns a clear error explaining that the database needs a one-time upgrade. After a successful `apply_upgrade`, reconnect the MCP server to restore the normal toolset. This is the MCP equivalent of the web maintenance page — see [Upgrading](../getting-started/upgrading.md).

## Privacy

The MCP server sends your data only to the model and embedding providers you set up. What a tool answers goes to the assistant that called it, though, and an assistant that runs in the cloud sends it on to its provider. To keep everything on your own machine, connect an assistant that uses a local model.

## See also

- [CLI reference: MCP Server](../reference/cli/mcp.md) — `chaoscypher mcp` command options and AI assistant configuration snippets
- [API reference: Grounding (MCP)](../reference/api/grounding.md) — read-only HTTP endpoints for node search, edge traversal, and neighbor discovery, an alternative to MCP for HTTP agents
