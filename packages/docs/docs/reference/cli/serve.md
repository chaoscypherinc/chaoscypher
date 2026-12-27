---
title: CLI Serve
description: Start a local Chaos Cypher API server with chaoscypher serve — the fastest way to expose the REST API to local tools and notebooks without the full Docker stack.
---

# Serve

The `serve` command starts a local API server backed by your knowledge graph database. It is meant for a quick look from local tools, notebooks or scripts, without a container.

```bash
chaoscypher serve --help
```

## Quick Start

```bash
chaoscypher serve
```

**Sample output:**

```
╭──────────────── Server ────────────────╮
│ ChaosCypher Local Server               │
│                                        │
│ Database: default                      │
│ API URL:  http://localhost:8081        │
│ Data dir: ~/.local/share/chaoscypher/databases/default │
╰────────────────────────────────────────╯

Database Statistics:
  Nodes: 247
  Edges: 612
  Templates: 8

Starting Cortex...
Press Ctrl+C to stop
```

## Options

| Option | Short | Default | Description |
|--------|-------|---------|-------------|
| `--port` | `-p` | `8081` | Port to listen on |
| `--host` | `-h` | `localhost` | Address to listen on. After [`chaoscypher network-access home-network`](index.md#network-access) Cortex listens on all addresses. The built-in server has no sign-in and stays on `localhost`, so leave this as it is |
| `--database` | `-d` | current database | Database to serve (see [Database selection](index.md#database-selection)) |
| `--reload` | | off | Auto-reload on file changes (development mode) |

## Examples

**Basic serve (default database, port 8081):**

```bash
chaoscypher serve
```

**Custom port:**

```bash
chaoscypher serve --port 9000
```

**Specific database:**

```bash
chaoscypher serve --database my-project
```

**Development mode with auto-reload:**

```bash
chaoscypher serve --reload
```

## Cortex Detection

`chaoscypher serve` uses whichever server backend is available:

1. **Full Cortex** (`chaoscypher-cortex` installed) — Launches the complete FastAPI application, without the nginx in front of it that checks sign-ins and API keys in the containers. Calls that need a sign-in, nearly all under `/api/v1`, therefore answer `401`, with an API key too. To use the whole API, run the [container](../../getting-started/installation.md). No worker runs beside it either, so nothing is imported or extracted.

2. **Built-in minimal server** (fallback) — If Cortex is not installed, a lightweight FastAPI application provides essential endpoints:

| Endpoint | Description |
|----------|-------------|
| `GET /health` | Server health check |
| `GET /api/v1/stats` | Database statistics |
| `GET /api/v1/nodes` | List nodes (supports `limit`, `offset`, `template_id`) |
| `GET /api/v1/nodes/{node_id}` | Get a node by ID |
| `GET /api/v1/edges` | List edges (supports `limit`, `offset`, `source_node_id`) |
| `GET /api/v1/templates` | List templates |
| `GET /api/v1/templates/{template_id}` | Get a template by ID |

:::note[What each server needs]

The built-in server needs the CLI's server extra:
```bash
pip install 'chaoscypher-cli[server]'
```
It has no sign-in: whoever can reach its port can read the graph, so keep it on `localhost`. In a container, `--host 0.0.0.0` lets in everybody who reaches the published port, also under "only this computer", because the server cannot tell callers apart there: publish the port on `127.0.0.1`. `serve` starts Cortex instead when the package `chaoscypher-cortex` is installed.

:::

## CORS

The built-in fallback server allows cross-origin requests from `http://localhost:3000` and `http://127.0.0.1:3000` by default (read-only methods only: `GET`, `OPTIONS`, `HEAD`). Override the allowlist via the `cors.dev_fallback_origins` setting. When using the full Cortex backend, CORS is configured via `settings.yaml`.

## Stopping the Server

Press `Ctrl+C` to stop the server gracefully.
