---
title: MCP Server CLI
description: Start a stdio MCP server with chaoscypher mcp to let Claude Desktop, Cursor, and other MCP-compatible AI assistants connect to your Chaos Cypher knowledge graph.
---

# MCP Server

Start an MCP (Model Context Protocol) server over stdio transport. This allows MCP-compatible AI assistants like Claude Desktop, Cursor, and others to connect directly to your Chaos Cypher knowledge graph.

## Usage

```bash
chaoscypher mcp [OPTIONS]
```

## Options

| Option | Description |
|--------|-------------|
| `--database, -d` | Database name (default: from settings) |
| `--mode, -m` | Tool access mode: `read` or `write` (default: from settings, usually `read`) |
| `--profile, -p` | Tool profile to serve: `full` or `memory` (default: from settings, usually `full`); `memory` serves the memory tools only: `recall`, `list_memories`, `digest` and `facts` in read mode, plus `remember` and `forget` in write mode |
| `--server-extraction` | Use server-side LLM for extraction instead of client-driven |
| `--help` | Show help message |

By default, extraction is client-driven: the MCP client (e.g. Claude) performs entity extraction itself after indexing. Use `--server-extraction` to have the server's LLM handle extraction instead.

If the database is blocked on a pending schema upgrade, the server offers its two [maintenance-mode](../../user-guide/mcp.md#maintenance-mode) tools only with `--mode write`; in read mode (the default) the command exits with an error that says to re-run with `--mode write`, because the maintenance tools include destructive repair.

## Examples

```bash
# Start MCP server with default database
chaoscypher mcp

# Start MCP server with a specific database
chaoscypher mcp --database my-project

# Start MCP server in write mode
chaoscypher mcp --mode write

# Start with server-side extraction
chaoscypher mcp --server-extraction
```

## AI Assistant Configuration

### Claude Desktop

Add to `claude_desktop_config.json`:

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

### Claude Code

```bash
claude mcp add chaoscypher -- chaoscypher mcp
```

### Cursor

Add to Cursor MCP settings:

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

## How It Works

The MCP server creates an `Engine` instance connected to your local database and exposes Chaos Cypher tools via the stdio transport. The server runs until it is stopped: SIGTERM or Ctrl+C stop it cleanly, giving back a memory it was linking, and exit `143` / `130`.

No Docker or Valkey required — the CLI connects directly to the SQLite database via the Core library.

## Configuration

MCP tool access is controlled by settings in [`settings.yaml`](../../getting-started/configuration.md):

```yaml
mcp:
  mode: read           # "read" or "write"
  auto_extract: false  # Run extraction after document upload (default: false — MCP client drives extraction)
  profile: full        # "full" (every tool of the mode) or "memory" (the memory tools)
  tools: []            # Allowlist of tool names; empty serves the whole profile
```

See [MCP Server](../../user-guide/mcp.md) for the full list of available tools and configuration details.

## Several servers on one database

One `chaoscypher mcp -m write` per agent may serve the same database, beside `chaoscypher` commands on it. [Memory: several processes, one database](../../user-guide/memory.md#several-processes-one-database) says what they can rely on.

## HTTP Transport

For HTTP-based MCP access (web clients, remote access), use the Cortex API endpoint at `/api/v1/mcp` instead. It is available whenever Cortex runs: the all-in-one container serves it at `http://localhost/api/v1/mcp`, the `make docker-dev` stack at port 8080.

## See also

- [Mount](mount.md) — pull a knowledge package and serve it over this same server in one command

- [User guide: MCP Server](../../user-guide/mcp.md) — full list of available tools, write mode, client-driven extraction, and configuration details
- [API reference: Grounding (MCP)](../../reference/api/grounding.md) — read-only HTTP endpoints for node search, edge traversal, and neighbor discovery, an alternative to MCP for HTTP agents
