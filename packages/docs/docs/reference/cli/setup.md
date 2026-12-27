---
title: Setup Wizard
description: Run chaoscypher setup to configure your LLM provider — interactive wizard covering provider selection, model config, API key entry, embedding setup, and connection testing.
---

# Setup

The `setup` command runs an interactive wizard that configures your LLM provider for entity extraction and AI-powered features. It handles provider selection, model configuration, API key collection, and connection testing.

```bash
chaoscypher setup --help
```

## Quick Start

Run the wizard with no arguments to step through the full configuration interactively:

```bash
chaoscypher setup
```

**Sample wizard flow:**

```
╭──────────── Chaos Cypher Setup Wizard ────────────╮
│ Configure LLM for entity extraction               │
╰───────────────────────────────────────────────────╯

Choose LLM Provider:

 [1]  Ollama        Local LLM - Free, private, no API key required
 [2]  OpenAI        GPT-4o - Cloud-based, requires API key
 [3]  Anthropic     Claude - Cloud-based, requires API key
 [4]  Google Gemini Gemini Pro - Cloud-based, requires API key

Select provider [1]:

How much GPU VRAM do you have?

  [1]  16GB  (RTX 4080, 5080)        → qwen3.5:9b     → gemma4:12b
  [2]  20GB  (RTX A4000, A4500)      → qwen3.5:9b     → gemma4:12b
  [3]  24GB  (RTX 4090, 3090)        → qwen3.8:27b    → muse-glimmer-1.5:30b
  [4]  32GB  (RTX 5090)              → qwen3.6:35b-a3b → gemma4:31b
  [5]  48GB  (A6000, 2x 4090)        → qwen3.6:35b-a3b → gemma4:31b
  [6]  96GB  (RTX 6000 Pro)          → gpt-oss:120b   → gemma4:31b
  [7]  128GB (DGX Spark, Ryzen AI Max+ 395) → gpt-oss:120b → gemma4:31b
  [8]  Custom                        I'll specify models manually
  How these models were chosen: https://chaoscypher.com/leaderboard

Select VRAM tier [3]:

Applying 24GB VRAM preset...
  Chat model: qwen3.8:27b
  Extraction model: muse-glimmer-1.5:30b
  Vision model: qwen3-vl:30b
  Context window: 16384

Configure embedding provider? [y/N]:

  Embedding auto-configured: ollama / qwen3-embedding:4b

╭─────────────── Configuration Complete ──────────────────╮
│  Provider          ollama                               │
│  URL               http://localhost:11434               │
│  Chat Model        qwen3.8:27b                          │
│  Extraction Model  muse-glimmer-1.5:30b                 │
│  Context Window    16384                                │
│                                                         │
│  Embedding Provider  ollama                             │
│  Embedding Model     qwen3-embedding:4b               │
│  Config File         ~/.local/share/chaoscypher/settings.yaml │
╰─────────────────────────────────────────────────────────╯

Next steps:
  chaoscypher source add document.pdf  # Process a document
  chaoscypher chat                     # Start interactive chat
```

## Options

| Option | Short | Description |
|--------|-------|-------------|
| `--provider {ollama,openai,anthropic,gemini}` | `-p` | Pre-select a provider (skip the selection prompt) |
| `--vram INT` | | VRAM size in GB for Ollama (applies matching VRAM preset) |
| `--non-interactive` | | CI/script mode — reads configuration from environment variables |
| `--test/--no-test` | | Test provider connectivity after configuration (default: `--test`) |
| `--force` | `-f` | Reconfigure even if already configured |

## Providers

| Provider | API Key Required | Environment Variable | What Gets Configured |
|----------|-----------------|---------------------|---------------------|
| `ollama` | No | — | Ollama URL, chat model, extraction model, vision model, context window |
| `openai` | Yes | `OPENAI_API_KEY` | API key, chat model, extraction model, vision model |
| `anthropic` | Yes | `ANTHROPIC_API_KEY` | API key, chat model, extraction model, vision model |
| `gemini` | Yes | `GEMINI_API_KEY` | API key, chat model, extraction model, vision model |

The wizard configures separate models for chat (interactive conversation) and extraction (entity and relationship extraction from documents). Vision models are optional and enable image understanding.

## VRAM Presets (Ollama)

When using Ollama, select a VRAM tier to automatically apply a suggested model configuration for your hardware. Each preset configures the chat, extraction, and vision models plus the context window (`llm.ollama_num_ctx`):

| VRAM | Example GPUs | Chat Model | Extraction Model | Vision Model | Context Window |
|------|-------------|------------|------------------|--------------|----------------|
| 16 GB | RTX 4080, 5080 | qwen3.5:9b | gemma4:12b | qwen3-vl:8b | 16384 |
| 20 GB | RTX A4000, A4500 | qwen3.5:9b | gemma4:12b | qwen3-vl:8b | 24576 |
| 24 GB | RTX 4090, 3090 | qwen3.8:27b | muse-glimmer-1.5:30b | qwen3-vl:30b | 16384 |
| 32 GB | RTX 5090 | qwen3.6:35b-a3b | gemma4:31b | qwen3-vl:30b | 32768 |
| 48 GB | A6000, 2x 4090 | qwen3.6:35b-a3b | gemma4:31b | qwen3-vl:30b | 49152 |
| 96 GB | RTX 6000 Pro | gpt-oss:120b | gemma4:31b | qwen3-vl:30b | 49152 |
| 128 GB | DGX Spark, Ryzen AI Max+ 395 | gpt-oss:120b | gemma4:31b | qwen3-vl:30b | 65536 |

The CLI wizard applies a preset's models and its Ollama context window (`llm.ollama_chat_model`, `ollama_extraction_model`, `ollama_vision_model`, `ollama_num_ctx`). The preset JSON plugins in `chaoscypher_core/services/presets/plugins/vram_*.json` also carry per-tier LLM limits (`ollama_num_batch`, `llm.ai_context_window`, `llm.ai_max_tokens`, `llm.extraction_max_tokens`, `llm.thinking_for_chat: false`) which the web setup wizard applies; the CLI leaves them at their defaults. Every value can be adjusted afterwards with [`chaoscypher config set`](config.md#set-a-value).

Choose **Custom** to specify models manually if your hardware is not listed or you prefer different models.

## Skip Provider Selection

Pass `--provider` to skip straight to the provider-specific configuration:

```bash
# Jump directly to Ollama setup
chaoscypher setup --provider ollama

# Jump directly to Ollama setup with a VRAM preset
chaoscypher setup --provider ollama --vram 24

# Jump directly to OpenAI setup
chaoscypher setup --provider openai
```

## Who can reach the server

At the end the wizard asks *Let other computers on your home network reach this installation?* The default is No: `chaoscypher serve` then answers only this computer. Run setup again and Enter keeps your earlier answer. On an installation from before this question it says what applies today, and Enter keeps that. Change it at any time with [`chaoscypher network-access`](index.md#network-access).

A run with `--non-interactive` answers No on a new installation and prints that. An installation that is already set up keeps what it has.

## Non-Interactive CI Mode

Use `--non-interactive` for scripts, Docker entrypoints, or CI pipelines. In this mode the wizard detects the provider from environment variables automatically:

```bash
# Provider auto-detected from env vars (openai takes priority over anthropic)
export OPENAI_API_KEY="sk-..."
chaoscypher setup --non-interactive

# Explicit provider + VRAM preset in one command
chaoscypher setup --non-interactive --provider ollama --vram 32

# Non-interactive mode never tests connectivity, so it works in CI where Ollama is not running
chaoscypher setup --non-interactive --provider ollama
```

**Auto-detection priority:** `OPENAI_API_KEY` → `ANTHROPIC_API_KEY` → `GEMINI_API_KEY` → `ollama`

A cloud provider needs its key: without the environment variable, and with no key stored from an earlier setup, the command saves nothing and exits 1.

In non-interactive mode the wizard reads the API key from the provider environment variable and persists it into `settings.yaml` (same as interactive setup). Keep the env var unset at runtime only if you intend the file copy to be the source of truth, and protect the settings file accordingly. Non-interactive mode runs no connection test (`--test`/`--no-test` has no effect there) and configures no embedding provider; on an install that is already set up it prints `Use --force to reconfigure.` and exits 0 without changing anything.

## Reconfiguring

If you have already run setup, the interactive wizard asks before overwriting the existing configuration (non-interactive mode changes nothing without `--force`). Use `--force` to bypass this prompt:

```bash
chaoscypher setup --force
```

## Connection Testing

By default, the wizard tests connectivity before saving:

- **Ollama** — makes a `GET /api/tags` request to the configured URL
- **OpenAI** — validates the API key against `GET /v1/models`
- **Anthropic** — sends a minimal test message to verify the key
- **Gemini** — validates the API key against the models list endpoint

Pass `--no-test` to skip testing in interactive mode (for example, when setting up ahead of installing a model):

```bash
chaoscypher setup --provider ollama --no-test
```

If the connection test fails, you are prompted whether to continue anyway.

## Embedding Provider

After LLM configuration, the interactive wizard optionally configures the embedding provider used for semantic search and RAG. If you are using Ollama, skip this step and no embedding provider is configured yet, the embedding provider is automatically set to Ollama with the default embedding model (a configured provider is kept).

On a first setup, or when the embedding model changes, setup also writes `search.vector_dimensions` to the chosen model's native size. A re-run that keeps the model keeps the configured size and prints `Kept search.vector_dimensions …` with the two commands that move to the native size on purpose (`chaoscypher config set search.vector_dimensions N`, then `chaoscypher source rebuild-search`, which re-embeds everything).

Available embedding providers: **Local CPU** (sentence-transformers), **Ollama** (GPU-accelerated), **OpenAI**, **Google Gemini**.
