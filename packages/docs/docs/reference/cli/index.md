---
title: CLI Reference
description: Complete reference for the chaoscypher CLI — source management, knowledge graph operations, AI chat, database management, local serving, and package sharing.
---

# CLI Reference

The Chaos Cypher CLI (`chaoscypher`) provides command-line access to all core features -- source management, knowledge graph operations, AI chat, database management, local serving, multi-package composition, and package sharing.

## Installation

```bash
# Install uv first: https://docs.astral.sh/uv/getting-started/installation/
uv sync --package chaoscypher-cli
```

Verify the installation:

```bash
uv run chaoscypher --version
```

```
chaoscypher, version X.Y.Z
```

## Help Output

Running `chaoscypher --help` displays the full list of available commands:

```
chaoscypher --help
Usage: chaoscypher [OPTIONS] COMMAND [ARGS]...

  Chaos Cypher CLI - Knowledge Graph Platform.

Options:
  --version  Show the version and exit.
  --help     Show this message and exit.

Commands:
  benchmark             Run and inspect the extraction benchmark
  chat                  Chat with AI using your knowledge graph
  network-access        Show or change who can reach this installation's server
  completions           Generate shell completion script (bash, zsh, fish)
  compose               Multi-package orchestration and composition
  config                View and manage CLI configuration
  db                    Manage databases (create, list, switch, delete,
                        info, migrate)
  diagnostics           Export diagnostic bundle for bug reports
  doctor                Run a comprehensive system diagnostic sweep
  graph                 Build and manage knowledge graphs
  health                Check system health status
  lexicon               Lexicon Hub - login, search, manage packages
  mcp                   Start MCP server over stdio
  memory                Export and link the memories the MCP memory tools store
  mount                 Pull a knowledge package and serve it over MCP
  pull                  Download a package from Lexicon Hub
  push                  Upload a package to Lexicon Hub
  render-orchestration  Render nginx/supervisord/valkey configs from
                        current Pydantic settings
  serve                 Start the local API server
  setup                 Configure LLM provider for extraction and chat
  source                Add, list, search, and manage document sources
  upgrade               Apply pending Alembic migrations (alembic upgrade
                        head)
```

## First-Time Setup

Run the setup wizard to configure your LLM provider:

```bash
chaoscypher setup
```

The wizard guides you through provider selection (Ollama, OpenAI, Anthropic, or Gemini), model configuration, and connection testing. For Ollama users, a VRAM-based preset system automatically selects appropriate models for your GPU.

```bash
# Skip the provider prompt
chaoscypher setup --provider ollama

# Ollama with a specific VRAM tier
chaoscypher setup --provider ollama --vram 24

# Non-interactive mode for CI/scripts (auto-detects provider from env vars)
chaoscypher setup --non-interactive
```

See [Configuration](config.md) for details.

## Command Reference

### Core Commands

| Command | Description |
|---------|-------------|
| [`setup`](config.md#setup-wizard) | Configure LLM provider (Ollama, OpenAI, Anthropic, Gemini) |
| [`chat`](chat.md) | Chat with AI using your knowledge graph (single message or interactive) |
| [`source`](sources.md) | Add, list, search, and manage document sources (includes `source quality`) |
| [`graph`](graph.md) | Build and manage knowledge graphs (nodes, links, templates, workflows, packages) |
| [`db`](database.md) | Manage databases (create, list, switch, delete, info, migrate) |
| [`health`](#health) | Check system health -- LLM, embedding, search, and database status |
| [`upgrade`](#upgrade) | Apply pending Alembic migrations (`alembic upgrade head`) |

### Package Management

| Command | Description |
|---------|-------------|
| [`lexicon`](lexicon.md) | Lexicon Hub authentication and package management |
| `pull` | Download a package from Lexicon Hub (shortcut for `lexicon pull`) |
| `push` | Upload a package to Lexicon Hub (shortcut for `lexicon push`) |

### Runtime Commands

| Command | Description |
|---------|-------------|
| [`mcp`](mcp.md) | Start [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) server for AI assistant integration |
| [`memory`](memory.md) | Export the memories the MCP memory tools store as a `.ccx` memory pack, and link the ones not linked yet (`memory relink`) |
| [`serve`](#serve) | Start a local API server |
| [`mount`](mount.md) | Pull a knowledge package and serve it over MCP |
| [`compose`](#compose) | Multi-package orchestration using `axiomatize.yaml` |

### Utility Commands

| Command | Description |
|---------|-------------|
| [`config`](config.md) | View and manage CLI configuration |
| [`network-access`](#network-access) | Show or change who can reach this installation's server |
| [`completions`](#shell-completions) | Generate shell completion scripts (bash, zsh, fish) |
| [`doctor`](utilities.md#doctor) | Run a comprehensive system diagnostic sweep (superset of `health`) |
| `diagnostics` | Export a diagnostic bundle for bug reports |
| [`benchmark`](benchmark.md) | Run and inspect the extraction benchmark |
| [`render-orchestration`](utilities.md#render-orchestration) | Render the nginx, supervisord and valkey configs from the current settings |

### Shortcuts

For convenience, some commands are available at both the top level and within their group:

| Shortcut | Equivalent | Purpose |
|----------|-----------|---------|
| `chaoscypher pull <pkg>` | `chaoscypher lexicon pull <pkg>` | Download a package |
| `chaoscypher push <path>` | `chaoscypher lexicon push <path>` | Upload a package |

Quality evaluation commands are available under `chaoscypher source quality` (e.g., `chaoscypher source quality score <id>`). See the [Quality reference](quality.md) for details.

## health

Check that all Chaos Cypher system components are reachable and configured. The check runs in parallel and reports the status of Ollama, your configured chat and extraction models, embeddings, the search index, and the graph database. It takes no options.

```bash
chaoscypher health
```

### Sample Output

``` { .text .no-copy }

  Chaos Cypher System Health
  -----------------------------------
  + Ollama          Connected at http://localhost:11434
  + Chat Model      qwen3.8:27b
  + Extraction      muse-glimmer-1.5:30b
  + Embeddings      qwen3-embedding:4b configured
  + Search Index    18,432 docs / 18,432 vectors
  + Database        247 entities / 612 relationships

  All systems healthy.

```

**Status indicators:**

| Symbol | Meaning |
|--------|---------|
| `+` (green) | Component is healthy |
| `x` (red) | Component has a problem |
| `!` (yellow) | Warning or not configured |

The command exits with status 0 if all checks pass, or non-zero if any check fails. For the full pre-launch sweep (which adds Lexicon hub, local Cortex API, settings-file, and stale-file checks) run `chaoscypher doctor`. See [Utility Commands → health](utilities.md#health) for the detailed check table.

---

## upgrade

Apply pending Alembic migrations against the configured database.

```bash
chaoscypher upgrade
```

It runs Core's `UpgradeService` — the same code path Cortex runs on startup and that `chaoscypher db migrate apply` and the `/upgrade` API use — against the resolved database. `chaoscypher upgrade` is the operator-grade alternative for ad-hoc invocations — for example, after restoring a backup or pulling a new release in a dev environment. (There is no repo-level `alembic.ini`; a bare `alembic upgrade head` has no database to connect to.)

### Options

| Option | Description |
|--------|-------------|
| `--database NAME` | Database to upgrade (defaults to the current database) |
| `--yes`, `-y` | Skip the confirmation prompt |

As `chaoscypher db migrate apply` does, it first lists any pending migration that needs confirmation (a tier above `safe_auto`, or one that would change your data, with each change listed) and asks before applying. A database with no schema yet is built without asking.

```bash
chaoscypher upgrade
```

When the schema is already at head the command prints `Schema is at head (<database>).` and exits 0; a failed migration exits non-zero.

See [Upgrading](../../getting-started/upgrading.md#operator-grade-upgrade-chaoscypher-upgrade) and [ADR-0006](../../architecture/adrs/0006-re-adopt-alembic.md) for background.

---

## serve

Start a local API server. This launches Cortex backed by your knowledge graph database.

```bash
chaoscypher serve
```

If Cortex is installed, it runs the full Cortex server. Otherwise, a built-in lightweight fallback server provides basic endpoints.

```
chaoscypher serve
╭──── Server ────╮
│ ChaosCypher Local Server           │
│                                    │
│ Database: default                  │
│ API URL:  http://localhost:8081    │
│ Data dir: ~/.local/share/chaoscypher/databases/default │
╰────────────────╯

Database Statistics:
  Nodes: 142
  Edges: 387
  Templates: 5

Starting Cortex...
Press Ctrl+C to stop
```

| Option | Description |
|--------|-------------|
| `--port, -p` | API port (default: `8081`) |
| `--host, -h` | Address to listen on (default: `localhost`, or what [`network-access`](#network-access) says) |
| `--database, -d` | Database to serve (default: the current database) |
| `--reload` | Auto-reload on file changes (dev mode) |

```bash
# Serve on a custom port
chaoscypher serve --port 9000

# Serve a specific database
chaoscypher serve --database my-project

# Enable auto-reload for development
chaoscypher serve --reload
```

## compose

Multi-package orchestration and composition. Combine multiple `.ccx` packages defined in an `axiomatize.yaml` configuration file into a unified knowledge system with merged graphs and shared contexts.

```bash
chaoscypher compose --help
```

```
chaoscypher compose --help
Usage: chaoscypher compose [OPTIONS] COMMAND [ARGS]...

  Multi-package orchestration and composition.

  Compose enables combining multiple .ccx packages defined in
  axiomatize.yaml into a unified knowledge system.

Options:
  --help  Show this message and exit.

Commands:
  build  Merge the packages into one database
  down   Stop the HTTP server
  init   Write a starter axiomatize.yaml
  mcp    Serve the composition to an MCP host
  run    Run a command against the composition
  up     Serve the composition over HTTP
```

### compose init

Write a starter `axiomatize.yaml` (optionally listing packages right away). See [`compose init`](compose.md#init).

```bash
chaoscypher compose init
chaoscypher compose init --name research ./research.ccx acme/eu-ai-act
```

### compose build

Compile an `axiomatize.yaml` into a runtime database. Resolves all referenced packages (from Lexicon Hub or local), downloads them, and merges them into a unified knowledge database ready for serving.

```bash
chaoscypher compose build
```

| Option | Description |
|--------|-------------|
| `--config, -c` | Path to composition config file (default: `axiomatize.yaml`) |
| `--clean / --no-clean` | Replace the composed database before building (default: on) |
| `--replace` | Delete a database in the output directory that no finished build made, and build in its place |

```bash
# Build from a custom config file
chaoscypher compose build --config my-compose.yaml

# Upsert onto the previous composition instead of replacing it
chaoscypher compose build --no-clean
```

### compose up

Start the composition defined in `axiomatize.yaml`. Builds the database if it does not exist or if `--build` is specified, then starts a knowledge server from the composed packages.

```bash
chaoscypher compose up
```

| Option | Description |
|--------|-------------|
| `--config, -c` | Path to composition config file (default: `axiomatize.yaml`) |
| `--port, -p` | API port (overrides config setting) |
| `--detach, -d` | Run in background |
| `--build, -b` | Force rebuild before starting |

```bash
# Start on a custom port
chaoscypher compose up --port 9000

# Start in the background
chaoscypher compose up --detach

# Force rebuild and start
chaoscypher compose up --build
```

### compose down

Stop the composition server started by `compose up --detach`. `up --detach` records the server's process id in `compose.pid` under the composition's data directory; `down` reads it and stops that process — see [compose down](compose.md#down).

```bash
chaoscypher compose down
```

| Option | Description |
|--------|-------------|
| `--config, -c` | Path to composition config file (default: `axiomatize.yaml`) |

### compose mcp

Serve the composition to an MCP host over stdio, building the composed database first if it does not exist yet. Put the command in your MCP client's server config. See [`compose mcp`](compose.md#mcp).

```bash
chaoscypher compose mcp
chaoscypher compose mcp -c research.yaml --mode write
```

### compose run

Execute a one-off command in the composition context. Sets environment variables for the composed database so scripts and tools can access the merged data.

```bash
chaoscypher compose run python script.py
```

| Option | Description |
|--------|-------------|
| `COMMAND` | Command and arguments to execute (required) |
| `--config, -c` | Path to composition config file (default: `axiomatize.yaml`) |

```bash
# Run tests against composed data
chaoscypher compose run pytest packages/*/tests/

# Run an analysis script with a custom config
chaoscypher compose run --config my-compose.yaml python analyze.py
```

## Global Options

The top-level CLI supports these options:

| Flag | Description |
|------|-------------|
| `--version` | Show the version and exit |
| `--help` | Show the help message and exit |

Many commands also take some of these options; the page of each command lists the ones it has:

| Flag | Description |
|------|-------------|
| `--json` | Output as JSON |
| `--quiet, -q` | Minimal output |
| `--verbose, -v` | Detailed output |
| `--database, -d` | Target database (default: the current database — `CHAOSCYPHER_DATABASE` env var, else the database set by `chaoscypher db switch`, else `default`) |

:::note

`-d default` is treated as no override — use `chaoscypher db switch default` to pin the `default` database when another is active. See [Database selection](#database-selection).

:::

## Database Selection

When a command's `--database`/`-d` flag is omitted, the CLI resolves the database in this order:

1. **`--database`/`-d` flag** — an explicit value other than `default`
2. **`CHAOSCYPHER_DATABASE`** environment variable
3. **`current_database`** in `settings.yaml` — set by [`chaoscypher db switch`](database.md#switch-database)
4. **`default`** — the fallback when none of the above are set

One surprising consequence: passing `-d default` explicitly is treated as *no override* (it is Click's default value, so the CLI cannot tell it apart from an omitted flag). If you have switched to another database and want a single command to hit `default`, set `CHAOSCYPHER_DATABASE=default` for that invocation or run `chaoscypher db switch default` first.

## network-access

Show or change who can reach this installation's server. `chaoscypher setup` asks the same question.

```bash
chaoscypher network-access                 # show the setting
chaoscypher network-access this-computer   # only this computer
chaoscypher network-access home-network    # other computers on your home network too
```

If you run `chaoscypher serve` in a container of your own, it cannot tell another device from this computer. The published port then decides who gets in: publish it on `127.0.0.1` for this computer only.

Start `chaoscypher serve` again after a change. In the Chaos Cypher container, use `cc-cortex network-access`; see [First login](../../getting-started/first-login.md#who-can-reach-it).

## Shell Completions

Generate tab completions for your shell using the `completions` command. Supports bash, zsh, and fish.

### Auto-install (recommended)

```bash
# Bash
chaoscypher completions bash --install

# Zsh
chaoscypher completions zsh --install

# Fish
chaoscypher completions fish --install
```

The `--install` flag writes the completion script directly to your shell configuration file (`~/.bashrc`, `~/.zshrc`, or `~/.config/fish/completions/chaoscypher.fish`).

### Manual installation

Print the completion script to stdout for manual setup:

```bash
# Print bash completions
chaoscypher completions bash

# Redirect to a file
chaoscypher completions bash > ~/.bash_completion.d/chaoscypher
```

### Other options

| Option | Description |
|--------|-------------|
| `SHELL` | Shell to generate for: `bash`, `zsh`, or `fish` (required) |
| `--install` | Install completions to shell config |
| `--uninstall` | Remove completions from shell config |
| `--show-install, -i` | Show detailed installation instructions |

```bash
# View installation instructions without installing
chaoscypher completions zsh --show-install

# Remove previously installed completions
chaoscypher completions bash --uninstall
```

## Configuration

All configuration lives in a single `settings.yaml` inside the data directory — the same file the web UI **Settings** page edits, so the CLI, the workers, and the web app always read one config. Manage it with [`chaoscypher config`](config.md) and [`chaoscypher setup`](config.md#setup-wizard); change the active database with [`chaoscypher db switch`](database.md#switch-database). The Lexicon login is stored there too.

The data directory holding `settings.yaml` is platform-specific:

| Platform | Data directory |
|----------|----------------|
| **Linux** | `~/.local/share/chaoscypher/` |
| **macOS** | `~/Library/Application Support/chaoscypher/` |
| **Windows** | `%LOCALAPPDATA%\chaoscypher\` |
| **Docker** | `/data/` |

If you are upgrading from a pre-unification version, the old client-only `cli.yaml` is no longer read at all — it is ignored with a one-line startup notice. Run `chaoscypher setup` once (or set values with `chaoscypher config set`), then delete the stale `cli.yaml`.

### Settings-driven CLI defaults

Several numeric defaults quoted throughout this reference are not fixed literals — they come from the `cli` settings group and can be changed with `chaoscypher config set`:

| Setting | Default | Used by |
|---------|---------|---------|
| `cli.list_page_size` | `50` | `--limit` for list commands (`graph node list`, `graph link list`, ...) |
| `cli.search_default_limit` | `20` | `--limit` for `source search` |
| `cli.serve_default_page_size` | `50` | Page size of the built-in `serve` `/nodes` and `/edges` endpoints |
| `cli.api_port` | `8081` | Default port for `chaoscypher serve` |

```bash
chaoscypher config set cli.search_default_limit 50
```

See [Configuration](config.md) for full details.
