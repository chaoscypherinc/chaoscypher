---
title: Settings API
description: Read and update Chaos Cypher configuration at runtime — LLM providers, Ollama instances, VRAM presets, embedding, and log level hot-reload.
---

# Settings API

Read and update application configuration at runtime. Manage VRAM presets, cloud model registries, Ollama connectivity, logging levels, and database reset operations.

**Base path:** `/api/v1/settings`

:::tip[Related pages]

- [Getting started: Configuration](../../getting-started/configuration.md) — `settings.yaml` reference, environment variables, and all settings groups explained

:::

---

## Get Settings

Returns the complete application settings object with all configuration groups.

```
GET /api/v1/settings
```

### Example Request

```bash
curl http://localhost/api/v1/settings
```

### Response

**Status:** `200 OK`

:::note[Trimmed for readability]

Response includes all configuration sections. Only key fields shown per section -- see `settings.yaml` reference for the complete schema.

:::

:::info[Secrets are masked]

Secret fields (API keys, tokens, passwords) are always masked in responses — a configured secret is returned as the placeholder string `"configured"`, an unset one as `null`. Plaintext secret values are never echoed back.

:::

```json
{
  "app_name": "Chaos Cypher",
  "current_database": "default",
  "data_dir": "/data",
  "dark_mode": true,
  "auto_enable": true,
  "local_auth": {
    "cookie_name": "cc_session",
    "cookie_ttl_seconds": 2592000,
    "cookie_secure": false
  },
  "llm": {
    "chat_provider": "ollama",
    "ollama_instances": [
      {
        "id": "default",
        "name": "Default",
        "base_url": "http://host.docker.internal:11434",
        "enabled": true,
        "healthy": true
      }
    ],
    "ollama_load_balancing": "round_robin",
    "ollama_chat_model": "qwen3:30b-instruct",
    "ollama_num_batch": 512,
    "ollama_num_ctx": 32768,
    "openai_api_key": null,
    "openai_chat_model": "gpt-4.1",
    "anthropic_api_key": null,
    "anthropic_chat_model": "claude-sonnet-4-5",
    "gemini_api_key": null,
    "gemini_chat_model": "gemini-2.5-pro",
    "ai_max_tokens": 65536,
    "ai_temperature": 0.0,
    "thinking_for_chat": true,
    "enable_llm_queueing": true
    // + extraction models, context windows, streaming, cost tracking, etc.
  },
  "queue": {
    "queue_host": "127.0.0.1",
    "queue_port": 6379,
    "queue_database": 0
    // + queue_password, queue_ssl
  },
  "chunking": {
    "small_chunk_size": 900,
    "small_chunk_overlap": 150,
    "group_size": 4
    // + min/max chunk sizes, extraction density, normalization
  },
  "embedding": {
    "provider": "local",
    "model": "Qwen/Qwen3-Embedding-0.6B"
    // + openai_api_key, gemini_api_key, ollama_api_base, openai_api_base, gemini_api_base,
    //   ollama_instance_id, ollama_num_ctx, allow_model_download
  },
  "search": {
    "enable_vector_search": true,
    "vector_dimensions": 1024,
    "min_similarity_threshold": 0.55,
    "enable_rerank": true
    // + rerank model, fulltext language, candidate multiplier, etc.
  },
  "source_processing": {
    "auto_extract_entities": true,
    "entity_deduplication_mode": "semantic",
    "relationship_confidence_threshold": 0.5
    // + dedup thresholds, max ratios, etc.
  },
  "export": {
    "export_version": "1.0.0",
    "export_license": "CC-BY-SA-4.0"
    // + package name, author, description, tags
  },
  "lexicon": {
    "url": "https://lexicon.chaoscypher.com",
    "api_path": "/api/v1"
    // + timeout, token, credentials
  },
  "paths": {
    "data_dir": "/data",
    "databases_subdir": "databases",
    "app_db_filename": "app.db"
    // + settings paths, graphs, search, imports, static dirs
  },
  "priorities": { "interactive": 100, "background": 50, "default": 1 },
  "timeouts": {
    "llm_chat_wait": 120,
    "http_request": 30,
    "hot_reload_delay": 10
    // + embedding, operation, worker, health check, ffmpeg timeouts
  },
  "ports": { "web_ui_api": 8080, "valkey": 6379 },
  "batching": {
    "embedding_batch_size": 512,
    "embedding_concurrency": 4,
    "max_upload_files": 20
    // + PDF batching, discovery, export, graph analysis limits, etc.
  },
  "pagination": {
    "default_page_size": 50,
    "max_page_size": 1000,
    "canvas_max_nodes": 5000,
    "canvas_max_edges": 15000
    // + list limits, history limits, citation page size
  },
  "retries": {
    "llm_max_retries": 3,
    "llm_worker_max_tries": 5,
    "operations_worker_max_tries": 5
    // + HTTP, extraction retries
  },
  "database": {
    "busy_timeout_ms": 60000,
    "cache_size_kb": 64000
    // + connection timeout, connection pool, commit retries, schema drift
  },
  "backoff": {
    "retry_delays": [2.0, 4.0, 8.0, 16.0],
    "max_seconds": 30
    // + backoff multipliers
  },
  "analysis": { "quick_sample_size": 5, "extraction_max_input_chars": 8000 },
  "chat_context": {
    "default_context_window": 32768,
    "history_allocation_percent": 0.50
    // + token estimates, preview lengths, response validation
  },
  "workers": { "operations_max_concurrent": 8, "health_report_interval": 2 },
  "cors": {
    "allowed_origins": []
    // empty: localhost origins are allowed automatically (dev_fallback_origins)
    // + allow_credentials, allow_methods, allow_headers
  },
  "custom_settings": {}
}
```

---

## Update Settings

Partially update application settings. Changes are persisted to `settings.yaml`. When the `llm`, `search`, `embedding`, `cache` or `graphrag` section changes, workers are notified via Valkey pub/sub to hot-reload their providers without restart.

```
PATCH /api/v1/settings
```

### Request Body

Any valid settings fields to update. Supports nested updates by passing the top-level group key.

What you leave out stays as it is, entries of a map included. `null` removes one entry of a map: `{"llm": {"openai_default_headers": {"X-Old": null}}}`.

Some settings belong to the deployment and are left as they are when sent; one sent with another value is named in `warnings`: `dev_mode`, every setting that says where a file or folder is (`tls`, `paths`, `backup.backup_dir`, `cache.dir`, `search.rerank_cache_dir`) and the secrets and paths of `local_auth`. Set those in `settings.yaml` or the environment.

A change of `security` after which you could not open Chaos Cypher from where you are is not saved. The answer is `409` with `WOULD_LOSE_ACCESS`. To save it all the same, send the request to `/api/v1/settings?accept_losing_access=true`. Once answered, `security.network_access` cannot go back to `unanswered` (`400`).

### Example Request

```bash
curl -X PATCH http://localhost/api/v1/settings \
  -H 'Content-Type: application/json' \
  -d '{
    "llm": {
      "chat_provider": "openai",
      "openai_api_key": "sk-..."
    },
    "search": {
      "min_similarity_threshold": 0.6
    }
  }'
```

### Response

**Status:** `200 OK`

```json
{
  "settings": {
    "app_name": "Chaos Cypher",
    "current_database": "default",
    "llm": {
      "chat_provider": "openai",
      "openai_api_key": "configured"
    },
    "search": {
      "min_similarity_threshold": 0.6,
      "vector_dimensions": 2560
    }
  },
  "warnings": [
    {
      "field": "search.vector_dimensions",
      "message": "Vector dimensions changed from 1024 to 2560. You have 3,400 existing embeddings that were generated at 1024 dimensions. These will be cleared and only newly indexed data will appear in vector search. To restore search for existing sources, re-extract or re-import them after this change.",
      "severity": "warning"
    }
  ]
}
```

:::info[Secrets are masked]

As with [Get Settings](#get-settings), secret fields in the response are masked (`"configured"` when set, `null` when unset). Sending the masked placeholder back in a PATCH is ignored rather than stored, so round-tripping a fetched settings object never wipes a real secret.

:::

:::info[Automatic trigger sync]

When `enable_auto_embedding` changes, system triggers for the `node.create` event are switched on or off. Only system workflows are affected -- user-created workflows remain unchanged.

:::

:::warning[Warnings]

The response may include warnings when a change has side effects. For example, changing `vector_dimensions` warns about orphaned embeddings that need regeneration. A value that was saved while the environment sets another one is named too: the environment's stays in use.

:::

---

## Reset Settings

Reset all settings to their default values. The `settings.yaml` file is overwritten with defaults. Only the answer who can reach the installation stays (`security.network_access`, with `security.allowed_hosts`).

```
POST /api/v1/settings/reset
```

### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/reset
```

### Response

**Status:** `200 OK`

Returns the complete default `Settings` object (same schema as [Get Settings](#get-settings)).

---

## Get Logging Level

Get the current application logging level.

```
GET /api/v1/settings/logging/level
```

### Example Request

```bash
curl http://localhost/api/v1/settings/logging/level
```

### Response

**Status:** `200 OK`

```json
{
  "level": "INFO",
  "numeric_level": 20,
  "available_levels": ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
}
```

---

## Set Logging Level

Change the application logging level in real-time. No restart required.

```
POST /api/v1/settings/logging/level
```

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `level` | string | **Yes** | One of: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |

### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/logging/level \
  -H 'Content-Type: application/json' \
  -d '{"level": "WARNING"}'
```

### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "old_level": "INFO",
  "new_level": "WARNING",
  "message": "Logging level changed from INFO to WARNING"
}
```

---

## VRAM Presets

VRAM presets provide pre-configured LLM model and parameter selections optimized for different GPU memory sizes. Presets are loaded from built-in defaults and optionally from user plugins in `data/plugins/presets/`.

### List Presets

List all available VRAM presets, sorted by VRAM size (ascending).

```
GET /api/v1/settings/presets
```

#### Example Request

```bash
curl http://localhost/api/v1/settings/presets
```

#### Response

**Status:** `200 OK`

```json
{
  "presets": [
    {
      "name": "vram_16gb",
      "display_name": "16GB VRAM",
      "description": "High-end consumer configuration: a 9B chat model and a 12B extraction model with larger context. Great for complex documents and multi-turn conversations.",
      "vram_gb": 16,
      "gpu_examples": ["RTX 4080 Super", "RTX 5080", "RTX 4080", "RX 7900 XT"],
      "version": "1.0.0",
      "author": "ChaosCypher Team",
      "builtin": true,
      "ollama_settings": {
        "ollama_chat_model": "qwen3.5:9b",
        "ollama_extraction_model": "gemma4:12b",
        "ollama_vision_model": "qwen3-vl:8b",
        "ollama_num_ctx": 16384,
        "ollama_num_batch": 512
      },
      "llm_settings": {
        "ai_context_window": 16384,
        "ai_max_tokens": 32768,
        "extraction_max_tokens": 8192,
        "thinking_for_chat": false
      }
    },
    {
      "name": "vram_24gb",
      "display_name": "24GB VRAM",
      "description": "Enthusiast tier configuration for 27B-class models with large context windows. Excellent for research and complex knowledge extraction.",
      "vram_gb": 24,
      "gpu_examples": ["RTX 4090", "RTX 3090", "RTX A5000", "RTX 3090 Ti"],
      "version": "1.0.0",
      "author": "ChaosCypher Team",
      "builtin": true,
      "ollama_settings": {
        "ollama_chat_model": "qwen3.8:27b",
        "ollama_extraction_model": "muse-glimmer-1.5:30b",
        "ollama_vision_model": "qwen3-vl:30b",
        "ollama_num_ctx": 16384,
        "ollama_num_batch": 512
      },
      "llm_settings": {
        "ai_context_window": 16384,
        "ai_max_tokens": 65536,
        "extraction_max_tokens": 16384,
        "thinking_for_chat": false
      }
    },
    { "...": "... 5 more presets (vram_20gb, vram_32gb, vram_48gb, vram_96gb, vram_128gb) ..." }
  ],
  "count": 7
}
```

---

### Get Preset

Get a specific VRAM preset by ID.

```
GET /api/v1/settings/presets/{preset_id}
```

#### Path Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `preset_id` | string | **Yes** | Preset identifier (e.g., `vram_24gb`) |

#### Example Request

```bash
curl http://localhost/api/v1/settings/presets/vram_24gb
```

#### Response

**Status:** `200 OK`

```json
{
  "name": "vram_24gb",
  "display_name": "24GB VRAM",
  "description": "Enthusiast tier configuration for 27B-class models with large context windows. Excellent for research and complex knowledge extraction.",
  "vram_gb": 24,
  "gpu_examples": ["RTX 4090", "RTX 3090", "RTX A5000", "RTX 3090 Ti"],
  "version": "1.0.0",
  "author": "ChaosCypher Team",
  "builtin": true,
  "ollama_settings": {
    "ollama_chat_model": "qwen3.8:27b",
    "ollama_extraction_model": "muse-glimmer-1.5:30b",
    "ollama_vision_model": "qwen3-vl:30b",
    "ollama_num_ctx": 16384,
    "ollama_num_batch": 512
  },
  "llm_settings": {
    "ai_context_window": 16384,
    "ai_max_tokens": 65536,
    "extraction_max_tokens": 16384,
    "thinking_for_chat": false
  }
}
```

:::note[404 Not Found]

Returned when no preset exists with the given ID.

:::

---

### Apply Preset

Apply a VRAM preset to update LLM settings. Workers are notified via Valkey pub/sub to hot-reload their providers.

```
POST /api/v1/settings/presets/apply
```

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `preset_id` | string | **Yes** | Preset to apply (e.g., `vram_24gb`) |

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/presets/apply \
  -H 'Content-Type: application/json' \
  -d '{"preset_id": "vram_24gb"}'
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "preset_id": "vram_24gb",
  "preset_name": "24GB VRAM",
  "settings_updated": {
    "ollama_chat_model": "qwen3.8:27b",
    "ollama_extraction_model": "muse-glimmer-1.5:30b",
    "ollama_vision_model": "qwen3-vl:30b",
    "ollama_num_ctx": 16384,
    "ollama_num_batch": 512,
    "ai_context_window": 16384,
    "ai_max_tokens": 65536,
    "extraction_max_tokens": 16384,
    "thinking_for_chat": false,
    "ollama_quick_preset": "vram_24gb"
  },
  "message": "Applied 24GB VRAM preset successfully",
  "missing_models": []
}
```

:::info[What gets updated]

Applying a preset writes **every key** in the preset's `ollama_settings` and `llm_settings` — for built-in presets that includes the chat, extraction, **and** vision models, `ollama_num_ctx`/`ollama_num_batch`, `ai_context_window`, `ai_max_tokens`, `extraction_max_tokens`, and thinking flags — plus `ollama_quick_preset` (preset tracking). API keys, URLs, and Ollama instances are untouched, but model selections **are** overwritten.

:::

:::note[404 Not Found]

Returned when no preset exists with the given ID.

:::

---

## Cloud Models

The cloud model registry provides metadata about available models for cloud LLM providers (OpenAI, Anthropic, Gemini). Use these endpoints to populate model selection dropdowns and display capabilities and pricing.

### List All Cloud Models

Get all available cloud LLM models grouped by provider.

```
GET /api/v1/settings/cloudmodels
```

#### Example Request

```bash
curl http://localhost/api/v1/settings/cloudmodels
```

#### Response

**Status:** `200 OK`

```json
{
  "providers": {
    "openai": {
      "display_name": "OpenAI",
      "models": [
        {
          "id": "gpt-4.1",
          "display_name": "GPT-4.1",
          "context_window": 1047576,
          "max_output_tokens": 32768,
          "supports_vision": true,
          "supports_tools": true,
          "recommended": true,
          "pricing": {
            "input_per_million": 2.0,
            "output_per_million": 8.0
          },
          "notes": null
        }
      ]
    },
    "anthropic": {
      "display_name": "Anthropic",
      "models": [
        {
          "id": "claude-sonnet-4-5",
          "display_name": "Claude Sonnet 4.5",
          "context_window": 200000,
          "max_output_tokens": 64000,
          "supports_vision": true,
          "supports_tools": true,
          "recommended": true,
          "pricing": {
            "input_per_million": 3.0,
            "output_per_million": 15.0
          },
          "notes": null
        }
      ]
    },
    "gemini": {
      "display_name": "Google Gemini",
      "models": [
        {
          "id": "gemini-2.5-pro",
          "display_name": "Gemini 2.5 Pro",
          "context_window": 1048576,
          "max_output_tokens": 65536,
          "supports_vision": true,
          "supports_tools": true,
          "recommended": true,
          "pricing": {
            "input_per_million": 1.25,
            "output_per_million": 10.0
          },
          "notes": null
        }
      ]
    }
  }
}
```

---

### List Models by Provider

Get available models for a specific cloud provider.

```
GET /api/v1/settings/cloudmodels/{provider}
```

#### Path Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `provider` | string | **Yes** | Provider ID: `openai`, `anthropic`, or `gemini` |

#### Example Request

```bash
curl http://localhost/api/v1/settings/cloudmodels/anthropic
```

#### Response

**Status:** `200 OK`

```json
[
  {
    "id": "claude-sonnet-4-5",
    "display_name": "Claude Sonnet 4.5",
    "context_window": 200000,
    "max_output_tokens": 64000,
    "supports_vision": true,
    "supports_tools": true,
    "recommended": true,
    "pricing": {
      "input_per_million": 3.0,
      "output_per_million": 15.0
    },
    "notes": null
  }
]
```

:::note[404 Not Found]

Returned when no provider exists with the given ID.

:::

---

## Ollama Verification

### Verify Ollama URL

Verify that an Ollama instance is running and reachable at the given URL. Checks basic connectivity, retrieves the list of installed models, and reports the Ollama version.

```
POST /api/v1/settings/ollama/verify
```

### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `url` | string | **Yes** | Ollama base URL to verify (e.g., `http://localhost:11434`) |
| `timeout` | integer | No | Request timeout in seconds. Uses `timeouts.ollama_verify_timeout` from settings if not provided |

### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/ollama/verify \
  -H 'Content-Type: application/json' \
  -d '{"url": "http://localhost:11434", "timeout": 5}'
```

### Response (Success)

**Status:** `200 OK`

```json
{
  "success": true,
  "message": "Ollama is running and reachable",
  "version": "0.6.2",
  "models": ["qwen3:30b-instruct", "snowflake-arctic-embed2", "llama3:8b"],
  "model_count": 3,
  "response_time_ms": 42,
  "error_type": null
}
```

### Response (Failure)

**Status:** `200 OK`

```json
{
  "success": false,
  "message": "Connection refused: could not connect to http://localhost:11434",
  "version": null,
  "models": null,
  "model_count": null,
  "response_time_ms": null,
  "error_type": "connection_error"
}
```

:::info[Always returns 200]

This endpoint always returns `200 OK` regardless of Ollama reachability. Check the `success` field to determine connectivity status. The `error_type` field provides a machine-readable error classification when `success` is `false`.

:::

---

## Ollama Model Management

Manage Ollama models directly from the API -- list installed models, pull new ones, remove unused models, and inspect model details.

### List Installed Models

```
GET /api/v1/settings/ollama/models
```

List all models installed on the configured Ollama instance.

#### Example Request

```bash
curl http://localhost/api/v1/settings/ollama/models
```

#### Response

**Status:** `200 OK`

```json
{
  "instances": [
    {
      "instance_id": "default",
      "instance_name": "Default",
      "base_url": "http://ollama:11434",
      "healthy": true,
      "models": [
        {
          "name": "qwen3:30b-instruct",
          "size": 18200000000,
          "modified_at": "2026-03-01T12:00:00Z",
          "digest": "sha256:abc123..."
        },
        {
          "name": "snowflake-arctic-embed2",
          "size": 1200000000,
          "modified_at": "2026-02-15T08:00:00Z",
          "digest": "sha256:def456..."
        }
      ]
    }
  ]
}
```

The response is a list of *instances*, not a flat list of models — one
entry per configured Ollama instance, each carrying its own model list.

| Field | Type | Description |
|-------|------|-------------|
| `instance_id` | string | Configured Ollama instance identifier |
| `instance_name` | string | Display name for the instance |
| `base_url` | string | Instance base URL |
| `healthy` | bool | Whether the instance responded to the list request |
| `models` | object[] | Models on this instance — `name`, `size`, `modified_at`, `digest` |

---

### Pull Model

```
POST /api/v1/settings/ollama/models/pull
```

Pull (download) a model from the Ollama registry. Returns a Server-Sent Events (SSE) stream with real-time download progress.

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | **Yes** | Model name to pull (e.g. `qwen3:30b-instruct`) |
| `instance_id` | string | No | Target Ollama instance; pulls to **all** instances when omitted |

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/ollama/models/pull \
  -H 'Content-Type: application/json' \
  -d '{"model": "qwen3:8b-instruct"}'
```

#### Response (SSE Stream)

**Status:** `200 OK` with `Content-Type: text/event-stream`

```
data: {"status": "downloading", "completed": 1048576, "total": 4800000000, "instance_id": "default"}
data: {"status": "downloading", "completed": 2097152, "total": 4800000000, "instance_id": "default"}
data: {"status": "success", "instance_id": "default"}
```

Error events carry `{"status": "error", "error": "...", "instance_id": "..."}`.

---

### Remove Model

```
DELETE /api/v1/settings/ollama/models/remove
```

Remove an installed model from Ollama.

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | **Yes** | Model name to remove |
| `instance_id` | string | No | Target Ollama instance; removes from **all** instances when omitted |

#### Example Request

```bash
curl -X DELETE http://localhost/api/v1/settings/ollama/models/remove \
  -H 'Content-Type: application/json' \
  -d '{"model": "qwen3:8b-instruct"}'
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "results": [
    { "instance_id": "default", "success": true }
  ]
}
```

`success` is `true` only when the removal succeeded on every targeted
instance; `results` carries one entry per instance (`instance_id`,
`success`, and an `error` message on some failures — see below). A model
that Ollama doesn't recognize is **not** a 404 — Ollama's delete call
returns a non-200 status, that instance's `results` entry reports
`"success": false` with **no** `error` key, and the endpoint still
returns `200 OK`:

```json
{
  "success": false,
  "results": [
    { "instance_id": "default", "success": false }
  ]
}
```

A connection/network failure while reaching the Ollama instance is a
separate case: that instance's entry additionally carries an `error`
message:

```json
{
  "success": false,
  "results": [
    { "instance_id": "default", "success": false, "error": "Model removal failed" }
  ]
}
```

---

### Get Model Details

```
GET /api/v1/settings/ollama/models/{model:path}/details
```

Get detailed information about a specific installed Ollama model, including parameter count, quantization, and capabilities. The `{model:path}` parameter accepts model names containing slashes and colons (e.g. `qwen3:30b-instruct`).

#### Path Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `model` | string | **Yes** | Model name (e.g. `qwen3:30b-instruct`). Colons and slashes are allowed. |

#### Example Request

```bash
curl http://localhost/api/v1/settings/ollama/models/qwen3:30b-instruct/details
```

#### Response

**Status:** `200 OK`

The `instance_id` query parameter selects which Ollama instance to query
(default `"default"`).

```json
{
  "modelfile": "# Modelfile generated by \"ollama show\"...",
  "parameters": "stop \"<|im_start|>\"\nstop \"<|im_end|>\"",
  "template": "{{ if .System }}<|im_start|>system...",
  "model_info": {
    "general.architecture": "qwen3",
    "general.parameter_count": 30000000000,
    "general.quantization_version": "Q4_K_M"
  },
  "details": {
    "format": "gguf",
    "family": "qwen3",
    "parameter_size": "30B",
    "quantization_level": "Q4_K_M"
  }
}
```

#### Errors

| Status | Reason |
|--------|--------|
| `404` | Model not found on Ollama instance |

---

## Reset Operations

Destructive operations that reset parts of the application database. Lightweight resets (`reset/workflows`, `reset/chats`, `reset/queue`, `reset/source_processing`, `seed/templates`) run inline and return a `ResetResponse` with success status and operation-specific statistics. Heavy operations — [Clean Up Orphaned Graph Items](#clean-up-orphaned-graph-items), [Reset Knowledge](#reset-knowledge), and [Reset All](#reset-all) — are queued to the background worker and return `202 Accepted` with a `QueuedResetResponse`; poll `GET /api/v1/queue/tasks/{task_id}/result` for the statistics payload.

:::danger[Irreversible]

All reset operations permanently delete data and cannot be undone. Back up your database before proceeding.

:::

### Reset Workflows

Reset the workflow system (tools, workflows, triggers) to factory defaults.

```
POST /api/v1/settings/reset/workflows
```

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/reset/workflows
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "data": {
    "status": "success",
    "workflows_deleted": 5,
    "workflow_executions_deleted": 17,
    "user_tools_deleted": 2,
    "triggers_deleted": 4,
    "trigger_executions_deleted": 9,
    "workflows_created": 3,
    "system_tools_created": 40,
    "triggers_created": 2
  }
}
```

**Deletes:** All custom workflows, execution history, user tools, triggers, and trigger history.

**Recreates:** System tools (40+), default workflows (3), default triggers (2).

---

### Reset Chats

Delete all conversations and messages.

```
POST /api/v1/settings/reset/chats
```

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/reset/chats
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "data": {
    "status": "success",
    "chats_deleted": 12
  }
}
```

---

### Reset Queue

Reset the queue system, cancelling all active jobs and clearing statistics.

```
POST /api/v1/settings/reset/queue
```

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/reset/queue
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "data": {
    "status": "success",
    "message": "Queue system reset successfully",
    "tasks_cancelled": 2,
    "tasks_deleted": 58,
    "results_deleted": 58,
    "queues_cleared": 3
  }
}
```

**Deletes:** All active/queued jobs (cancelled), completed/failed/cancelled task records, token usage statistics, cost tracking data, task history.

**Preserves:** Queue configuration.

---

### Reset Source Processing

Delete every source and its processing history (imports, chunks, extraction jobs). This releases every source from the knowledge graph: nodes and edges that only sources attest are deleted with them, and only person-made nodes and edges survive. To keep your graph, delete individual sources instead.

```
POST /api/v1/settings/reset/source_processing
```

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/reset/source_processing
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "data": {
    "status": "success",
    "source_files_deleted": 15,
    "staged_chunks_deleted": 2340,
    "entity_embeddings_deleted": 180,
    "extraction_tasks_deleted": 15,
    "extraction_jobs_deleted": 15,
    "uploads_deleted": 15,
    "uploads_left": 0,
    "old_texts_deleted": 0,
    "imports_directory_deleted": true
  }
}
```

**Deletes:** Every source (committed ones included) with its chunks and citations, the nodes and edges only sources attest, staged document chunks, entity embeddings, chunk extraction jobs and tasks, and the sources' [uploaded files](#uploaded-files-and-resets). The `imports_directory_deleted` flag reports whether the database's legacy `imports/` folder was removed.

**Preserves:** Person-made nodes and edges, workflows, tools, triggers, conversations.

---

### Reset Knowledge

Reset the entire knowledge base (combined reset of sources, graph, and search indices).

```
POST /api/v1/settings/reset/knowledge
```

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/reset/knowledge
```

#### Response

**Status:** `202 Accepted`

```json
{
  "task_id": "task-abc-123",
  "status": "queued",
  "operation_type": "reset_knowledge_base",
  "message": "Reset operation queued for background execution"
}
```

The reset runs on the background worker. Poll `GET /api/v1/queue/tasks/{task_id}/result` for the statistics payload (`status`, `message`, `sources_deleted`, `chunks_deleted`, `nodes_deleted`, `edges_deleted`, `templates_deleted`, `uploads_deleted`, `uploads_left`, `old_texts_deleted`, `imports_directory_deleted` — a boolean for whether the legacy `imports/` folder was removed — and `search_indices_cleared`, a boolean).

**Deletes:** Import history and file records, discovery sessions and AI suggestions, knowledge graph (nodes, edges, templates), document sources (sources, chunks, citations, tags) with their [uploaded files](#uploaded-files-and-resets), search indices (full-text and vector).

**Preserves:** Workflows, tools, triggers, conversations, queue statistics.

---

### Reset All

Nuclear reset -- deletes everything and recreates the database with factory defaults.

```
POST /api/v1/settings/reset/all
```

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `confirmation` | string | **Yes** | Must be exactly `"CONFIRM"` to proceed |

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/reset/all \
  -H 'Content-Type: application/json' \
  -d '{"confirmation": "CONFIRM"}'
```

#### Response

**Status:** `202 Accepted`

```json
{
  "task_id": "task-abc-123",
  "status": "queued",
  "operation_type": "reset_all",
  "message": "Reset operation queued for background execution"
}
```

The reset runs on the background worker. Poll `GET /api/v1/queue/tasks/{task_id}/result` for the statistics payload (`status`, `action`, `uploads_deleted`, `uploads_left`, `old_texts_deleted`, `workflows_created`, `system_tools_created`, `triggers_created`).

**Deletes:** Everything in the database (all knowledge graph nodes, edges, templates, search indices, chats, workflows), the sources' [uploaded files](#uploaded-files-and-resets), the queue history, and the database's legacy `imports/` folder.

The file `app.db` itself stays: its content is replaced in one transaction by that of a new database, so a failure before that changes nothing, and running processes go on with the new content. Backups, and copies a restore kept beside the database, are not deleted.

**Recreates:** Fresh database with system defaults, system tools (40+), default workflows (3), default triggers (2).

:::note[400 Bad Request]

Returned when `confirmation` is not set to `"CONFIRM"`.

:::

### Uploaded files and resets

`reset/source_processing`, `reset/knowledge` and `reset/all` delete the files of every source they remove: the upload itself (`databases/<db>/sources/<source_id>/`), the page images made from it (`databases/<db>/images/<source_id>/`) and the copy of its text that versions up to 0.8.0 kept (`sources/<source_id>/original.txt` in the data folder). **A backup does not contain them**, so restoring one brings the sources back without their files. Keep your own copies.

The rows go first, then the files, so a reset that fails leaves both. Other databases' files, backups, an upload still under way and a file a source only reads in place (`/data/mcp`) are not touched, and a link is removed without following it. The folder of the old text copies is shared by all databases: a copy stays while another database, such as a folder you copied by hand, has an upload with the same id.

`uploads_deleted` counts the sources whose files are gone, `uploads_left` those with files that could not be deleted, `old_texts_deleted` the old text copies among them. All three are `null` when `reset/all` could not read which sources a damaged database had: their files could not be looked up and may remain, and `action` says so. The worker deletes the uploads and images left over in the active database later, with their old text copies (`source_recovery.orphan_files_retention_days`, 1 day by default).

---

## Cleanup Operations

### Clean Up Orphaned Graph Items

Safe maintenance operation that removes graph items with invalid references. Primarily useful for cleaning up legacy data before FK constraints were in place.

```
POST /api/v1/settings/cleanup/orphans
```

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/cleanup/orphans
```

#### Response

**Status:** `202 Accepted`

```json
{
  "task_id": "task-abc-123",
  "status": "queued",
  "operation_type": "cleanup_orphans",
  "message": "Reset operation queued for background execution"
}
```

The cleanup runs on the background worker (it can take tens of seconds on large graphs). Poll `GET /api/v1/queue/tasks/{task_id}/result` for the statistics payload (`edges_scanned`, `edges_removed`, `nodes_scanned`, `nodes_removed`, `templates_scanned`, `templates_removed`).

**Removes:** Edges pointing to non-existent nodes, nodes with `source_id` pointing to non-existent sources, templates with `source_id` pointing to non-existent sources (except system templates).

**Preserves:** Nodes/edges with `source_id=NULL` (intentionally unlinked: chat, workflows, manual), system templates, all valid nodes and edges with proper references.

---

## Seed Operations

### Re-seed Default Templates

Re-seed default system templates. This is a safe operation that only creates templates that do not already exist.

```
POST /api/v1/settings/seed/templates
```

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/seed/templates
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "data": {
    "status": "success",
    "message": "Default templates seeded successfully"
  }
}
```

**Creates (if missing):** Default node templates (Note, Item, Person, Organization, etc.), default edge templates (link, works_at, located_in, etc.), system templates (Workflow, etc.).

:::info[Idempotent]

This endpoint is safe to call multiple times. Existing templates are not modified or duplicated.

:::

---

## TLS Configuration

Manage TLS certificates for HTTPS. All TLS endpoints require authentication.

### Get TLS Status

```
GET /api/v1/settings/tls/status
```

Returns the current TLS configuration state.

```bash
curl http://localhost/api/v1/settings/tls/status
```

**Response** `200 OK`

```json
{
  "enabled": true
}
```

---

### Generate Self-Signed Certificate

```
POST /api/v1/settings/tls/selfsigned
```

Generate a self-signed TLS certificate and enable HTTPS. The answer comes once nginx serves the certificate; if it does not, you get `409` and the previous state is put back (this holds for a custom certificate too). Suitable for local development and self-hosted deployments where certificate warnings are acceptable. Accepts an optional `hostname` query parameter to set the certificate's subject.

```bash
curl -X POST "http://localhost/api/v1/settings/tls/selfsigned?hostname=localhost"
```

**Response** `200 OK`

```json
{
  "status": "enabled",
  "mode": "self-signed"
}
```

---

### Upload Custom Certificate

```
POST /api/v1/settings/tls/custom
```

Upload a custom TLS certificate and private key (e.g. from Let's Encrypt or a CA). Both are PEM; the certificate may be followed by its chain, and the key has no passphrase. A key that belongs to another certificate is refused with `400`.

```bash
curl -X POST http://localhost/api/v1/settings/tls/custom \
  -F "cert_file=@fullchain.pem" \
  -F "key_file=@privkey.pem"
```

**Response** `200 OK`

```json
{
  "status": "enabled",
  "mode": "custom"
}
```

---

### Disable TLS

```
DELETE /api/v1/settings/tls
```

Disable TLS and revert to plain HTTP.

```bash
curl -X DELETE http://localhost/api/v1/settings/tls
```

**Response** `204 No Content`

No response body.

---

## Embedding Models

Manage local embedding models (HuggingFace Sentence Transformers downloaded to the data directory).

### List Curated Embedding Models

```
GET /api/v1/settings/embedding/models
```

Returns the curated list of supported embedding models with metadata. Used to populate the model selection UI.

```bash
curl http://localhost/api/v1/settings/embedding/models
```

**Response** `200 OK`

`curated` is a list of vetted local/Ollama models; `cloud` is a dictionary keyed by provider id (`openai`, `gemini`, ...) whose values are lists of cloud models. `defaults` names the model a new setup starts from on `ollama` and on `local`.

```json
{
  "defaults": {
    "ollama": { "model": "qwen3-embedding:4b", "dimensions": 2560 },
    "local": { "model": "Qwen/Qwen3-Embedding-0.6B", "dimensions": 1024 }
  },
  "curated": [
    {
      "name": "Qwen3 Embedding 0.6B",
      "local": "Qwen/Qwen3-Embedding-0.6B",
      "ollama": "qwen3-embedding:0.6b",
      "dimensions": 1024,
      "mrl": true,
      "default": false
    }
  ],
  "cloud": {
    "openai": [
      {
        "name": "Text Embedding 3 Large",
        "model": "text-embedding-3-large",
        "dimensions": 3072,
        "mrl": true,
        "current": true
      }
    ]
  }
}
```

---

### List Downloaded Local Models

```
GET /api/v1/settings/embedding/local/models
```

Returns embedding models already downloaded to the local data directory.

```bash
curl http://localhost/api/v1/settings/embedding/local/models
```

**Response** `200 OK`

```json
{
  "models": [
    {
      "id": "Qwen/Qwen3-Embedding-0.6B",
      "name": "Qwen3-Embedding-0.6B",
      "path": "/data/models/embeddings/models--Qwen--Qwen3-Embedding-0.6B"
    }
  ]
}
```

---

### Download Local Embedding Model

```
POST /api/v1/settings/embedding/local/models
```

Download a HuggingFace embedding model to the local data directory. This is a **blocking** operation: the model is downloaded and validated before the response returns (which can take minutes for large models). There is no background queuing or polling.

```bash
curl -X POST http://localhost/api/v1/settings/embedding/local/models \
  -H "Content-Type: application/json" \
  -d '{"model": "Qwen/Qwen3-Embedding-0.6B"}'
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `model` | string | **Yes** | HuggingFace model ID to download |

**Response** `200 OK`

```json
{
  "model_name": "Qwen/Qwen3-Embedding-0.6B",
  "native_dimensions": 1024,
  "download_time_ms": 12345
}
```

---

### Delete Local Embedding Model

```
DELETE /api/v1/settings/embedding/local/models/{model_id:path}
```

Remove a downloaded embedding model from the local data directory. The `{model_id:path}` parameter accepts model IDs containing slashes (e.g. `Qwen/Qwen3-Embedding-0.6B`).

```bash
curl -X DELETE "http://localhost/api/v1/settings/embedding/local/models/Qwen/Qwen3-Embedding-0.6B"
```

**Response** `204 No Content` (empty body)

| Status | Description |
|--------|-------------|
| `404` | Model not found locally |

## Public & Host Settings

### Get Public Settings

Returns the subset of `Settings` that the SPA needs to render the UI and make API calls with the correct defaults (page sizes, polling intervals, timeouts, etc.). Reachable without authentication.

```
GET /api/v1/settings/public
```

#### Example Request

```bash
curl http://localhost/api/v1/settings/public
```

#### Response

**Status:** `200 OK`

A flat DTO of frontend-relevant values (representative subset shown — never includes secrets):

```json
{
  "pagination_default_page_size": 50,
  "pagination_max_page_size": 1000,
  "search_default_result_limit": 10,
  "search_debounce_ms": 300,
  "batch_max_upload_files": 20,
  "intervals_status_poll_ms": 10000,
  "cache_default_stale_time_ms": 30000,
  "http_default_timeout_ms": 30000,
  "chat_message_max_length": 500000
}
```

The full catalog spans these field groups:

| Prefix | Contents |
|--------|----------|
| `pagination_*` | Default/max page sizes, workflow-execution fetch limit |
| `search_*` | Default result limit, similarity threshold, omnibar entity/source limits, input debounce |
| `batch_*` | Upload file/byte caps, upload timeouts, bulk-operation size, polling attempt/wait limits, graph source page size |
| `recovery_*` | Source-recovery warn threshold and max attempts |
| `intervals_*` | Polling intervals (logs, status, chat fallback), SSE skip-poll window, MCP staleness threshold, spotlight hover debounce |
| `cache_*` | React Query staleTime/gcTime defaults and graph-snapshot refetch intervals |
| `http_*` | Frontend HTTP client default timeout |
| `web_*` | Site import: page cap, preview debounce, how many left-out pages a message names |
| (validation lengths) | `chat_title_max_length`, `chat_message_max_length`, `pause_reason_max_chars` |

---

### Get Host Access Hint

Returns what the server knows about how this caller reached it. Auth-exempt, used by the setup wizard and the network access settings.

```
GET /api/v1/settings/host
```

#### Example Request

```bash
curl http://localhost/api/v1/settings/host
```

#### Response

**Status:** `200 OK`

```json
{
  "request_host": "localhost",
  "is_loopback": true,
  "in_container": true,
  "published_on": "this_computer",
  "would_lose_access": false
}
```

`published_on` is what the start command says with `CHAOSCYPHER_PUBLISHED_ON`: `this_computer`, `network` or `unknown`.
`would_lose_access` says whether this caller could not come back once `security.network_access` is `this_computer`.

---

## LLM Verification & Health

### Verify Cloud LLM Provider

Verify a cloud LLM provider's API key against its public endpoint.

```
POST /api/v1/settings/llm/verify
```

#### Request Body

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `provider` | string | **Yes** | Cloud provider name (`openai`, `anthropic`, or `gemini`) |
| `api_key` | string | **Yes** | The API key to verify |

#### Example Request

```bash
curl -X POST http://localhost/api/v1/settings/llm/verify \
  -H 'Content-Type: application/json' \
  -d '{"provider": "openai", "api_key": "sk-..."}'
```

#### Response

**Status:** `200 OK`

```json
{
  "success": true,
  "message": "Key is valid",
  "provider": "openai"
}
```

---

### Get LLM Health Status

Snapshot of the currently-selected LLM chat provider's health.

```
GET /api/v1/settings/llm/health
```

#### Example Request

```bash
curl http://localhost/api/v1/settings/llm/health
```

#### Response

**Status:** `200 OK`

```json
{
  "provider": "ollama",
  "configured": true,
  "verified": true,
  "last_verified_at": "2026-03-09T14:30:00+00:00",
  "missing_models": []
}
```

---

## Response Schema Reference

### ResetResponse

Returned by the synchronous reset and seed endpoints. The queued endpoints
(`cleanup/orphans`, `reset/knowledge`, `reset/all`) instead return
`QueuedResetResponse` (`{task_id, operation_type}`) at `202 Accepted`.

| Field | Type | Description |
|-------|------|-------------|
| `success` | boolean | Whether the operation completed successfully |
| `data` | object | Operation-specific statistics (varies by endpoint) |

### SettingsUpdateResponse

Returned by the [Update Settings](#update-settings) endpoint.

| Field | Type | Description |
|-------|------|-------------|
| `settings` | object | The complete updated settings object |
| `warnings` | list[SettingsWarning] | Warnings about side effects of the changes (may be empty) |

### SettingsWarning

| Field | Type | Description |
|-------|------|-------------|
| `field` | string | The settings field that triggered the warning |
| `message` | string | Human-readable description of the side effect |
| `severity` | string | `"warning"` or `"info"` |

### VRAMPresetResponse

| Field | Type | Description |
|-------|------|-------------|
| `name` | string | Preset identifier |
| `display_name` | string | Human-readable preset name |
| `description` | string | What this preset is optimized for |
| `vram_gb` | integer | Target GPU VRAM in gigabytes |
| `gpu_examples` | list[string] | Example GPUs that match this VRAM tier |
| `version` | string | Preset version |
| `author` | string | Preset author |
| `builtin` | boolean | Whether this is a built-in preset or user-provided |
| `ollama_settings` | object | Ollama model and parameter overrides |
| `llm_settings` | object | LLM behavior overrides |

### ApplyPresetResponse

| Field | Type | Description |
|-------|------|-------------|
| `success` | boolean | Whether the preset was applied successfully |
| `preset_id` | string | The ID of the applied preset |
| `preset_name` | string | Display name of the applied preset |
| `settings_updated` | object | Key-value pairs of all settings that were changed |
| `message` | string | Human-readable confirmation message |
| `missing_models` | list[string] | Configured-but-not-pulled Ollama models, surfaced for an immediate UI warning |

### OllamaVerifyResponse

| Field | Type | Description |
|-------|------|-------------|
| `success` | boolean | Whether Ollama is reachable |
| `message` | string | Human-readable status message |
| `version` | string or null | Ollama version (when reachable) |
| `models` | list[string] or null | List of installed model names (when reachable) |
| `model_count` | integer or null | Number of installed models (when reachable) |
| `response_time_ms` | integer or null | Round-trip time in milliseconds (when reachable) |
| `error_type` | string or null | Machine-readable error classification (when unreachable) |

### CloudModelInfo

| Field | Type | Description |
|-------|------|-------------|
| `id` | string | Model identifier used in API calls |
| `display_name` | string | Human-readable model name |
| `context_window` | integer | Maximum input context window in tokens |
| `max_output_tokens` | integer | Maximum output tokens per request |
| `supports_vision` | boolean | Whether the model supports image inputs |
| `supports_tools` | boolean | Whether the model supports tool/function calling |
| `recommended` | boolean | Whether this model is recommended for use |
| `pricing` | object or null | Pricing with `input_per_million` and `output_per_million` (USD) |
| `notes` | string or null | Additional notes about the model |

### LoggingLevelResponse

| Field | Type | Description |
|-------|------|-------------|
| `level` | string | Current level name |
| `numeric_level` | integer | Numeric Python logging level |
| `available_levels` | list[string] | All valid level names |

### SetLoggingLevelResponse

| Field | Type | Description |
|-------|------|-------------|
| `success` | boolean | Whether the level was changed |
| `old_level` | string | Previous logging level |
| `new_level` | string | New logging level |
| `message` | string | Human-readable confirmation |
