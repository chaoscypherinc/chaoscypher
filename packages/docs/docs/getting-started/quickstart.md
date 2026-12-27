---
id: quickstart
title: Quick Start
description: Start Chaos Cypher, let the setup wizard pick the models, and import, search and chat with your first document once they are downloaded.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';

# Quick Start

Start the container, answer three questions in the setup wizard, and download the models it picks. The clicks take a few minutes; with Ollama the one-time model download takes longest, so start it first and come back.

## 1. Start the services and get the models

Start the all-in-one container from the published image:

```bash
docker run -d --name chaoscypher --stop-timeout 60 \
  -p 127.0.0.1:80:80 \
  -p 127.0.0.1:443:443 \
  -e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1 \
  -v chaoscypher-data:/data \
  --add-host=host.docker.internal:host-gateway \
  ghcr.io/chaoscypherinc/chaoscypher:latest
```

This way only this computer can reach it. For other computers on your home network, see
[Who can reach it](installation.md#who-can-reach-it).

Wait for the container to become healthy, then open [http://localhost](http://localhost). The [setup wizard](first-login.md) asks for a username and password, who may reach the installation, your LLM provider, and the embedding provider.

With Ollama (the default) the wizard sets the models by your GPU memory. It starts with the 16 GB choice; pick yours if it is another one. Download what it chose, either with the download button beside each model in the wizard, or in a terminal. For the 16 GB choice:

```bash
ollama pull qwen3.5:9b               # chat
ollama pull gemma4:12b               # extraction
ollama pull qwen3-vl:8b              # images and scanned pages
ollama pull qwen3-embedding:4b       # search
```

:::warning[Adding documents waits for the models]

[Ollama's library](https://ollama.com/library) lists these four at 6.6, 7.6, 6.2 and 2.5 GB, about 23 GB together: the longest part of setup. Until every chat, extraction and vision model you chose is there, **Add Source** and chat stay off and a banner names what is missing. To start sooner, choose smaller models, set the vision model to **None (Disabled)**, or use a cloud provider. Ollama must be installed and running; see [Installation](installation.md#llm-provider-setup).

:::

When the wizard is done you land on the **Dashboard**, a live overview of your graph with entity, relationship, source, and quality counts plus a recent-activity feed.

![Dashboard with entities, relationships, quality and density meters, and recent activity feed](/img/screenshots/dashboard.png)

:::tip[Building from source instead]

If you cloned the repository, `make docker-up` builds and starts the same all-in-one container locally. The first build takes a few minutes; subsequent starts are faster.

:::

:::tip[Startup page]

When the container first starts, your browser shows a startup page with live health indicators for each service (Nginx, Cortex, Valkey, Neuron). The page auto-redirects to the application once all services are healthy — typically 30-60 seconds on first start.

:::

:::note[Development mode]

If you're using the multi-container dev setup (`make docker-dev`), the UI is at [http://localhost:3000](http://localhost:3000) instead.

:::

:::note[Calling the API from curl]

Every API request is authenticated: mint an API key in **Settings → General → API Keys**, export it as `CHAOSCYPHER_API_KEY`, and pass it as a Bearer header as the examples below do. They call `http://localhost/api/v1/...`, the nginx edge of the all-in-one container, which checks the key. The dev stack's direct Cortex port (`localhost:8080`) accepts only the edge's own token and answers `401` to a bare `curl`; use the key through the edge there too.

:::

## 2. Upload a document

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. Navigate to **Sources** in the sidebar
2. Click **Add Source** — in the dialog, drag-and-drop a PDF, Word document, or text file (or paste a URL to import a web page)
3. The file uploads and indexing starts immediately. Once the text is analyzed, the **Confirm extraction packs** dialog proposes the packs (technical, medical, legal, …) that fit the content. Confirm to queue entity extraction

![Sources page with the Add Source dialog and drag-and-drop](/img/screenshots/sources-upload-dialog.png)

![Dialog proposing the extraction packs once indexing finishes](/img/screenshots/domain-confirmation-dialog.png)

:::note[Confirm later if you prefer]

If you close the dialog, the source waits at **awaiting confirmation**. It can already be searched. Confirm the packs any time from the source's action menu.

:::

</TabItem>
<TabItem value="cli" label="CLI">


```bash
chaoscypher source add document.pdf
```

The CLI runs the full pipeline (upload → index → extract → commit) and shows a progress bar for each stage. It proposes the detected extraction packs and asks you to confirm before extracting — pass `--no-confirm` to accept the proposal automatically.

</TabItem>
<TabItem value="python" label="Python">


```python
from chaoscypher_core import ChaosCypher

result = ChaosCypher.add_document_sync("document.pdf")
print(f"Created {len(result.nodes)} nodes, {len(result.edges)} edges")
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl -X POST http://localhost/api/v1/sources \
  -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -F "file=@document.pdf"
```

**Response** `202 Accepted`:

```json
{
  "id": "src_abc123",
  "filename": "document.pdf",
  "status": "pending",
  "file_type": "pdf",
  "file_size": 204800,
  "created_at": "2026-03-09T14:30:00"
}
```

The source enters the processing pipeline automatically. Poll its status with [`GET /api/v1/sources/{id}`](../reference/api/sources.md#get-source) and watch the `status` field progress through the pipeline stages.

</TabItem>
</Tabs>


The processing pipeline has three stages:

| Stage | What happens | Time |
|-------|-------------|------|
| **Indexing** | Chunking + embedding for search | ~30s per 100 pages |
| **Confirmation** | You confirm the proposed extraction packs | One click |
| **Entity Extraction** | AI extracts entities and relationships | ~5min per 100 pages, depending on your GPU |

:::info[Status indicators]

Watch the status badge on your source file:
`indexing` → `indexed` (→ `awaiting_confirmation` until you confirm) → `extracting` → `extracted` → `committing` → `committed`

:::

## 3. Search your documents

Once a source reaches **indexed** status, you can search it — no need to wait for extraction:

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. Press **Ctrl+K** (**⌘K** on macOS) or click the search bar in the top bar to open the omnibar
2. Type a query (two or more characters) — results come from both keyword and semantic (vector) search, grouped into **Entities**, **Sources**, and **Chunks**
3. Click an entity to open it, a source to view it, or a chunk to jump to the matching text in its source

![Omnibar search showing matching entities with their connection counts](/img/screenshots/search-results.png)

:::note[First search]

The very first search may pause briefly while the reranker model (~600 MB) downloads.

:::

</TabItem>
<TabItem value="cli" label="CLI">


```bash
chaoscypher source search "your query here"
```

Supports `--mode keyword`, `--mode semantic`, or `--mode hybrid` (default).

</TabItem>
<TabItem value="python" label="Python">


```python
from chaoscypher_core import ChaosCypher

results = ChaosCypher.search_sync("your query here")
for r in results:
    print(f"{r.score:.3f}  {r.label}")
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl "http://localhost/api/v1/search?q=your+query+here&search_type=hybrid" -H "Authorization: Bearer $CHAOSCYPHER_API_KEY"
```

**Response** `200 OK`:

```json
{
  "data": [
    {
      "result_type": "chunk",
      "score": 0.89,
      "chunk": {
        "content": "The key findings indicate...",
        "filename": "document.pdf",
        "page_number": 3,
        "section": "Introduction"
      },
      "node": null
    }
  ],
  "type": "hybrid"
}
```

Available `search_type` values: `keyword`, `semantic`, `hybrid`. Add `&limit=10` to control result count.

</TabItem>
</Tabs>


## 4. Explore the knowledge graph

Once a source is **committed**, entities and relationships appear in the graph:

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. Navigate to **Graph** in the sidebar
2. The canvas shows extracted nodes (entities) and edges (relationships)
3. Click a node to see its properties, connected entities, and source evidence
4. Use the search bar to find specific entities
5. Try different layout options from the toolbar

![Interactive knowledge graph visualization with nodes and edges](/img/screenshots/graph-visualization.png)

</TabItem>
<TabItem value="cli" label="CLI">


```bash
# List all nodes
chaoscypher graph node list

# View a specific node with its connections
chaoscypher graph node get NODE_ID --include-links

# Search for entities
chaoscypher source search "entity name"
```

</TabItem>
<TabItem value="python" label="Python">


```python
from chaoscypher_core import Engine

with Engine("./data/databases/default") as engine:
    result = engine.list_nodes()
    for node in result.data:
        print(f"{node.label} ({node.template_id})")

    stats = engine.get_stats()
    print(f"Graph: {stats.nodes} nodes, {stats.edges} edges")
```

</TabItem>
<TabItem value="api" label="API">


```bash
# List all nodes
curl "http://localhost/api/v1/nodes?page=1&page_size=20&include_stats=true" -H "Authorization: Bearer $CHAOSCYPHER_API_KEY"

# Get a specific node with its connections
curl http://localhost/api/v1/nodes/{node_id}/connections -H "Authorization: Bearer $CHAOSCYPHER_API_KEY"
```

**Response** `200 OK` (list nodes):

```json
{
  "data": [
    {
      "id": "node-a1b2c3d4",
      "template_id": "person",
      "label": "Albert Einstein",
      "properties": {"field": "Physics"},
      "edge_count": 12,
      "citation_count": 3
    }
  ],
  "pagination": {"page": 1, "page_size": 20, "total": 87, "total_pages": 5, "has_next": true, "has_prev": false}
}
```

Use [`GET /api/v1/counts`](../reference/api/counts.md) for a quick summary of nodes, edges, templates, and sources.

</TabItem>
</Tabs>


## 5. Chat with your documents

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. Navigate to **Chat** in the sidebar
2. Start a new conversation
3. Ask a question about your uploaded document

The AI uses RAG to search your indexed content and provides answers with citations linking back to specific source chunks.

![Chat page with an AI answer ranking the top entities by PageRank, with entity chips](/img/screenshots/chat-conversation.png)

:::tip[Scoped chat]

Open the chat dropdown on a specific source to start a conversation scoped to that document only. The AI will only use content from that source.

:::

</TabItem>
<TabItem value="cli" label="CLI">


```bash
# Quick one-shot question
chaoscypher chat "What are the key findings?"

# Interactive chat session
chaoscypher chat
```

The CLI displays tool calls and citations inline as the response streams.

</TabItem>
<TabItem value="python" label="Python">


```python
from chaoscypher_core import Engine

async with Engine("./data/databases/default") as engine:
    response = await engine.chat("What are the key findings?")
    print(response.content)
```

:::note

`engine.chat` sends the prompt directly to the configured LLM provider — it does not search your indexed content or return citations. For document-grounded chat with citations, use the Web UI, CLI, or the `/chats` REST API shown in the other tabs.

:::

</TabItem>
<TabItem value="api" label="API">


```bash
# 1. Create a conversation
curl -X POST http://localhost/api/v1/chats \
  -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"title": "Quick Start Chat"}'

# 2. Submit a message for processing
curl -X POST http://localhost/api/v1/chats/{chat_id}/send \
  -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"content": "What are the key findings?"}'

# 3. Watch the live response (SSE) — survives disconnects; the answer
#    is persisted to the conversation either way
curl -N http://localhost/api/v1/chats/{chat_id}/events -H "Authorization: Bearer $CHAOSCYPHER_API_KEY"
```

The events endpoint returns Server-Sent Events with `content`, `tool_calls`, `tool_result`, and `done` events. The `done` event includes the final response with citations:

```
data: {"type": "content", "data": {"delta": "Based on", "accumulated": "Based on"}}
data: {"type": "done", "data": {"content": "Based on the analysis...", "chunk_citations": {...}}}
```

</TabItem>
</Tabs>


## 6. Manage databases

Chaos Cypher supports multiple isolated databases:

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. Open the **Database** selector at the top of the **Settings** page
2. Create a new database for a different project or topic
3. Switch between databases — each has its own sources, graph, and chat history

![Settings Models tab with the database dropdown open, showing database sizes](/img/screenshots/settings-database-selector.png)

</TabItem>
<TabItem value="cli" label="CLI">


```bash
# List all databases
chaoscypher db list

# Create a new database
chaoscypher db create research-project

# Switch to it
chaoscypher db switch research-project
```

</TabItem>
<TabItem value="python" label="Python">


```python
from chaoscypher_core import Engine

# Each Engine instance targets a specific database
with Engine("./data/databases/research-project") as engine:
    stats = engine.get_stats()
    print(f"Nodes: {stats.nodes}, Edges: {stats.edges}")
```

</TabItem>
<TabItem value="api" label="API">


```bash
# List all databases
curl http://localhost/api/v1/databases -H "Authorization: Bearer $CHAOSCYPHER_API_KEY"

# Create a new database
curl -X POST http://localhost/api/v1/databases \
  -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "research-project"}'

# Switch to it
curl -X PATCH http://localhost/api/v1/databases/current \
  -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name": "research-project"}'
```

**Response** `200 OK` (list databases):

```json
{
  "databases": [
    {"name": "default", "size": 524288, "last_modified": "2026-03-09T14:22:10+00:00"},
    {"name": "research-project", "size": 262144, "last_modified": "2026-03-09T15:00:00+00:00"}
  ]
}
```

</TabItem>
</Tabs>


:::warning Security defaults

By default, Cortex binds to `0.0.0.0`. Read the [self-hosted threat model](../security/self-hosted-threat-model.md) before exposing the service beyond loopback.

:::

## What's next?

- **[Sources guide](../user-guide/sources.md)** — Learn about batch uploads, URL imports, and processing options
- **[Knowledge Graph guide](../user-guide/knowledge-graph.md)** — Manual node creation, templates, and graph exploration
- **[Chat guide](../user-guide/chat.md)** — Scoped conversations, citations, and LLM configuration
- **[Configuration](configuration.md)** — Customize LLM providers, chunking, search, and more
