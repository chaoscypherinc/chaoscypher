---
id: knowledge-graph
title: Knowledge Graph
description: Explore and manage your Chaos Cypher knowledge graph — browse nodes and edges, edit properties, manage templates, and visualize entity relationships.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';
import CallingTheApi from '../_partials/_calling-the-api.md';

# Knowledge Graph

The knowledge graph is where extracted knowledge lives as structured data. Entities become **nodes**, connections become **edges**, and **templates** define the schema for each type.

<CallingTheApi />

## Nodes

Nodes represent entities extracted from your documents — people, organizations, concepts, technologies, locations, or any other named entity.

### Properties

Each node has:

| Field | Description |
|-------|-------------|
| **Label** | Display name (e.g., "Albert Einstein") |
| **Template** | Type schema defining properties (e.g., "Person") |
| **Properties** | Key-value pairs defined by the template |
| **Position** | X/Y coordinates on the graph canvas |
| **Embedding** | Vector representation for semantic search |

### Creating Nodes

Nodes are created in two ways:

1. **Automatic extraction** — AI extracts entities from your documents during the extraction pipeline
2. **Manual creation** — Create nodes directly through the graph canvas or API

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. Open the **Graph** page
2. Open the speed dial (the **+** button in the bottom-left corner) and choose **Create Item** — or right-click the canvas and choose **Create Item Here**
3. Select a template, enter a label, and fill in properties

![Entity detail page showing properties and metadata](/img/screenshots/entity-detail.png)

</TabItem>
<TabItem value="cli" label="CLI">


```bash
# Create with required flags; -t takes a template's ID or exact name (chaoscypher graph template list)
chaoscypher graph node create -t system_template_person -l "Marie Curie"

# Create with properties
chaoscypher graph node create -t system_template_person -l "Marie Curie" \
  -p nationality="Polish-French" -p field=Physics

# Interactive wizard (prompts for everything)
chaoscypher graph node create --interactive
```

</TabItem>
<TabItem value="python" label="Python">


```python
from chaoscypher_core import Engine

with Engine("./data/databases/default") as engine:
    node = engine.add_node("Person", "Marie Curie", properties={
        "nationality": "Polish-French",
        "field": "Physics",
    })
    print(f"Created: {node.label} ({node.id})")
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl -X POST http://localhost/api/v1/nodes \
  -H "Content-Type: application/json" \
  -d '{
    "template_id": "person-template-id",
    "label": "Marie Curie",
    "properties": {
      "nationality": "Polish-French",
      "field": "Physics"
    }
  }'
```

</TabItem>
</Tabs>


### Correcting Nodes and Edges {#correcting-by-hand}

You can change a node's label and properties on its page, in the canvas, with `chaoscypher graph node update`, through the API or with the Python SDK. Edges work the same way. **What you change by hand wins.** Deleting another source, importing one, or a later merge does not undo it.

- Only the fields you changed are kept. Every other field goes on following the sources.
- To undo a correction, set the field back to what the sources say. It then follows them again.
- A correction does not keep an item in the graph. When the last source that mentions it is deleted, the item goes, and your correction with it.
- When a merge joins two items you corrected, the corrections of both are kept. Where they differ, the item that stays wins.
- An AI agent's or the chat's `update_node` is not a correction by hand: a source that comes or goes can replace it, and it cannot change a field you corrected. The agent is told which fields it could not change. A script that uses the API, the CLI or the SDK counts as you.
- An item you typed in yourself is yours whole: an agent can add properties to it, but cannot change its name or the properties you gave it.
- An agent cannot delete an item you typed in or corrected, or one with a relationship you typed in or corrected. You can.
- **Re-extracting** a source, retrying its commit, or refreshing a page of a site reads its items again. Your corrections wait for that and go back on each item that returns with the same name and type. An item that does not return loses them. If the extraction fails or is cancelled, they wait for the next one that finishes. Deleting the source deletes them too, so adding it again starts fresh.
- An edge you drew yourself waits the same way when re-extracting takes one of its items away, and is drawn again when both items are back. If one does not come back, or two items now fit its name and type, the edge is gone. It is also gone when both have become one item. While the extraction of a source that mentions a missing item is failed or cancelled, the edge goes on waiting for one that finishes. The edge comes back as you drew it, but without the citations and the source mentions it had gained since. If you delete the source its type came from while it waits, it comes back with another type of that name, or as a plain `link`.
- The API lists an item's corrected fields as `corrected_fields`. The web interface does not show them yet.
- An exported package holds the corrected values. It does not say that they were corrected.

### Node Statistics

Each node tracks:

- **Edge count** — Number of relationships connected to this node
- **Citation count** — Number of source references supporting this node
- **Relationship types** — Types of connections to other nodes

### Citations

Nodes extracted from documents maintain **citations** — links back to the specific source chunks that mention them. Citations include:

- The source document and chunk
- The relevant text passage
- Confidence score
- Page number and section (when available)

View citations for any node to see the evidence behind extracted knowledge.

![Entity connections showing relationship types and counts](/img/screenshots/entity-connections.png)

## Edges

Edges represent relationships between nodes — "works at", "located in", "invented", etc.

### Properties

Each edge has:

| Field | Description |
|-------|-------------|
| **Label** | Relationship type (e.g., "works at") |
| **Source Node** | Starting node of the relationship |
| **Target Node** | Ending node of the relationship |
| **Template** | Edge type template |
| **Properties** | Additional relationship metadata |

### Creating Edges

Like nodes, edges are created through extraction or manually:

<Tabs>
<TabItem value="web-ui" label="Web UI">


1. On the **Graph** page, open the speed dial (the **+** button in the bottom-left corner) and choose **Create Link**
2. Select the source and target nodes, relationship type, and any properties

![Entity connections table with relationship labels](/img/screenshots/entity-connections.png)

</TabItem>
<TabItem value="cli" label="CLI">


```bash
# Create a directed link
chaoscypher graph link create nd_person1 nd_company1 --type system_edge_works_at

# Create with a custom label
chaoscypher graph link create nd_node1 nd_node2 \
  -t system_edge_influences -l "strongly influences"

# Create bidirectional links (creates two edges)
chaoscypher graph link create nd_node1 nd_node2 \
  -t system_edge_related_to --bidirectional
```

</TabItem>
<TabItem value="python" label="Python">


```python
from chaoscypher_core import Engine

with Engine("./data/databases/default") as engine:
    alice = engine.add_node("Person", "Alice")
    bob = engine.add_node("Person", "Bob")
    engine.add_edge("knows", alice, bob)
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl -X POST http://localhost/api/v1/edges \
  -H "Content-Type: application/json" \
  -d '{
    "template_id": "edge-template-id",
    "source_node_id": "node-1-id",
    "target_node_id": "node-2-id",
    "label": "discovered"
  }'
```

</TabItem>
</Tabs>


## Templates

Templates define the schema for nodes and edges. They specify what properties an entity type should have. Browse and edit templates from the **Templates** page in the sidebar.

![Templates page listing node and edge templates with type badges](/img/screenshots/templates-list.png)

### Node Templates

A node template defines an entity type:

```json
{
  "name": "Person",
  "description": "A human individual",
  "template_type": "node",
  "properties": [
    {"name": "nationality", "display_name": "Nationality", "property_type": "string", "required": false},
    {"name": "birth_date", "display_name": "Birth Date", "property_type": "string", "required": false},
    {"name": "occupation", "display_name": "Occupation", "property_type": "string", "required": false}
  ]
}
```

### Edge Templates

An edge template defines a relationship type:

```json
{
  "name": "Employment",
  "description": "Employment relationship between person and organization",
  "template_type": "edge",
  "properties": [
    {"name": "start_date", "display_name": "Start Date", "property_type": "string", "required": false},
    {"name": "role", "display_name": "Role", "property_type": "string", "required": false}
  ]
}
```

### Template Lifecycle

- Every database has a set of built-in templates. Committing an extracted source adds the ones it needs: one for each of the [core entity types](domains.md#the-floor) it contains, and one for each relationship type. An entity's finer type, shown as `Person · Character`, is kept on the node, not as a template of its own
- You can also create templates manually before extraction to guide the schema
- Deleting a template is blocked while nodes or edges are using it. `force=true` overrides the block by **also deleting every node and edge that uses the template** — it is a cascade delete, not just a confirmation skip
- Template embeddings can be regenerated for improved semantic matching

Templates also support `icon` and `color` fields for visual identification. The icon and color are displayed on graph nodes, entity cards, distribution charts, and extraction views, making it easy to distinguish entity types at a glance.

:::tip

You can edit the templates an extraction made, for example to add properties you want to fill in by hand.

:::

## Graph Canvas

The web UI provides an interactive graph canvas for exploring the knowledge graph.

![Interactive knowledge graph visualization](/img/screenshots/graph-visualization.png)

### Navigation

- **Pan** — Click and drag the background
- **Zoom** — Scroll wheel or pinch gesture
- **Select** — Click a node to select it; double-click it to open its details panel

### Exploring Connections

Double-click a node, or right-click it and choose **Edit Properties**, to open its **Properties** panel. It shows:

- Its label, template and properties, which you can change there
- Its connected nodes, each with the relationship's label and direction
- The source document it comes from

The **Entities** and **Relationships** pages in the sidebar list everything in the graph, whether the canvas shows it or not. An entity's own page shows more, in four tabs:

- **Details**: its type, properties and tags
- **Connections**: the entities it is connected to, as a list you can sort by most connected, by relationship or by name
- **Sources**: the citations from your documents
- **Raw JSON**: the stored record

![Entity detail with properties, connections, and metadata](/img/screenshots/entity-detail.png)

### Performance

The graph canvas uses a bulk API endpoint (`/api/v1/graph/canvas`) to load all nodes, edges, and templates in a single request with minimal data — only the fields needed for rendering (no embeddings or timestamps, and of the properties only the marks for what the extraction was unsure about). This keeps load times fast even for large graphs.

For extremely large graphs, rendering is capped at **5,000 nodes** and **15,000 edges** to prevent browser memory issues. If your graph exceeds these limits, the canvas shows part of the graph and says so; filter by source to see the rest. These limits are configurable in `settings.yaml` under `pagination.canvas_max_nodes` and `pagination.canvas_max_edges`.

### Source Filter

The graph canvas includes a source document filter that lets you narrow the view to only entities and relationships extracted from specific source documents. Use the source filter control to select one or more sources, and the graph will display only the relevant subset of nodes and edges.

### Search

Use the graph search bar to find specific entities by label. Results highlight matching nodes on the canvas.

### Batch Operations

For bulk changes, batch operations are processed asynchronously:

- **Batch create** — Create multiple nodes or edges at once
- **Batch update** — Update properties across multiple entities
- **Batch delete** — Remove multiple nodes or edges

Batch operations are queued and processed in the background. Monitor progress through the queue monitor.

## Graph Storage

The knowledge graph is persisted in `app.db` alongside all other application data. Three patterns serve reads at different depths: 1-hop neighbor lookups go through indexed SQL on `graph_edges`; multi-hop algorithms (PageRank, shortest path, community detection) load the graph into a [rustworkx](https://www.rustworkx.org/) compiled-Rust graph and run there; dashboard summaries read a precomputed snapshot row.

| Component | Description |
|-----------|-------------|
| **Database** | Nodes, edges, and templates stored in `app.db` tables (`graph_nodes`, `graph_edges`, `graph_templates`) |
| **1-hop SQL** | Indexed lookups on `source_node_id` / `target_node_id` for neighbor queries |
| **Graph algorithms** | rustworkx (compiled Rust) for shortest path, PageRank, components, bridges, centrality |
| **Dashboard snapshot** | `graph_snapshots` row with a precomputed `GraphBreakdown` payload, rebuilt after commits |

The storage backend is pluggable — SQLite ships as the default. Graphs are fully isolated between databases; switching databases loads a completely different graph.

For schema details, code examples, and trade-offs, see the architecture page: [Knowledge Graph Storage](../architecture/graph-storage.md).

## Source Groups

Entities extracted from one document can appear scattered across the graph — the LLM may not produce relationships between them. **Source groups** visually gather the entities that were extracted from the same source document under one root node. The nodes a source's extraction flagged as unresolved hang off that root in an **Unresolved (N)** hub; see [The Unresolved Node](domains.md#the-unresolved-node).

### How It Works

- Each committed source with extracted entities, whatever its type, gets a **virtual source group node** in the graph canvas
- Source group nodes are **not stored** in the database — they exist only in the visualization layer
- They don't affect search, GraphRAG, or any graph traversal operations

### Interacting with Source Groups

| Action | Result |
|--------|--------|
| **Double-click** source group node | Toggle expand/collapse |
| **Right-click** source group node | Context menu: Expand/Collapse, View Source Document |
| **Right-click** canvas | Expand All / Collapse All Source Groups |
| **Click** source group node | Selects it; an open properties panel shows the source's details |
| **Drag** source group node | All member entities move together |

### Collapsed vs Expanded

**Collapsed:** Only the source group node is visible. Every member entity is hidden, including those connected to other parts of the graph.

**Expanded (default):** All member entities are visible with thin provenance lines connecting them to the source group node. Semantic edges between members are also visible.

### Provenance on Entity Nodes

The properties panel of an entity that belongs to a source group has an **"Extracted from"** section with the source's name. Clicking it selects the source group node in the graph.
