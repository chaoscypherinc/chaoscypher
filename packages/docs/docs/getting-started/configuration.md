---
id: configuration
title: Configuration
description: Configure Chaos Cypher via settings.yaml and environment variables — LLM providers, embedding, auth, queue, and strict YAML validation with typo suggestions.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';

# Configuration

Chaos Cypher is configured through a YAML settings file and environment variables. Most settings can also be changed from the web UI **Settings** page at runtime.

A save from the web page or with `chaoscypher config set` writes only the values you changed. What an environment variable sets is never written to the file and wins over it, also right after a save; the answer to the save and the log name a saved value that is overridden this way. If the file has a mistake, a save is refused and names the line or the setting; the file stays as it is. Changes made with the command line while the server runs are kept, and the server takes them over at its next settings save or restart.

## Strict configuration validation

Unknown top-level keys in `settings.yaml` raise `ConfigError` at startup with a closest-match suggestion. For example, a typo like `embedding_settings:` instead of `embedding:` produces:

```
ConfigError: Unrecognized top-level setting(s) in /data/settings.yaml:
  - embedding_settings (did you mean 'embedding'?)
```

This prevents misconfigured deployments from silently falling back to defaults.

## Settings File

The primary configuration file is `settings.yaml`, located in the data directory. The location depends on how you run Chaos Cypher:

- **Docker (all-in-one):** `/data/settings.yaml` (inside the container, persisted via volume mount)
- **Docker (multi-container):** `/data/settings.yaml` inside the `app-data` named volume (same path as all-in-one) — edit via `docker exec -it <cortex-container> vi /data/settings.yaml`, or locate the volume on the host with `docker volume inspect`
- **Local / CLI:** Platform-specific data directory (e.g., `~/.local/share/chaoscypher/settings.yaml` on Linux, `%LOCALAPPDATA%\chaoscypher\settings.yaml` on Windows)

The file is auto-generated with sensible defaults on first startup. You can also configure settings from the web UI **Settings** page.

Settings follow a nested structure matching the settings groups below. Any setting not specified uses its default value.

```yaml
# Example settings.yaml
current_database: default
dark_mode: true

llm:
  chat_provider: ollama
  ollama_chat_model: qwen3:30b-instruct

embedding:
  provider: local
  model: Qwen/Qwen3-Embedding-0.6B

search:
  enable_vector_search: true
  min_similarity_threshold: 0.55

chunking:
  small_chunk_size: 900
  small_chunk_overlap: 150
```

## LLM Configuration

Controls which LLM provider is used for chat and extraction.

### Provider Selection

```yaml
llm:
  chat_provider: ollama       # ollama | openai | anthropic | gemini
```

A provider counts as chosen when you name it in one of these ways:

- the setup page or `chaoscypher setup`;
- `llm.chat_provider` in `settings.yaml`, by hand or with `chaoscypher config set`;
- `CHAOSCYPHER_LLM_PROVIDER` in the environment, used when `settings.yaml` names none;
- `CHAOSCYPHER_LLM__CHAT_PROVIDER` in the environment, which wins over `settings.yaml`;
- in Python, with `Engine(settings=…)`, `Engine(provider=…)`, `Engine(api_key=…)` or `ChaosCypher.configure(…)`.

An install where nobody named one makes no model call on its own: memories are stored and found, but not
linked, and imported documents get no summary.

### Ollama (Default)

Ollama is configured exclusively through the `ollama_instances` list. On
first boot the backend seeds a single default instance pointed at
`http://localhost:11434`; the `CHAOSCYPHER_OLLAMA_URL` environment variable
overrides the seeded URL, and the Docker deployments set it to
`http://host.docker.internal:11434` so the container reaches an Ollama
running on the host. The seed happens on first boot only — an existing
`settings.yaml` is never rewritten. A minimal config only needs the model
name:

```yaml
llm:
  chat_provider: ollama
  ollama_chat_model: qwen3:30b-instruct
  ollama_extraction_model: null  # Uses chat model if null
```

Not sure which extraction model to run? The [leaderboard](/leaderboard) ranks local
models by how well they follow the extraction prompt, filtered by the VRAM you have.

To override the default URL (e.g. talking to an Ollama on another host),
edit the seeded instance:

```yaml
llm:
  chat_provider: ollama
  ollama_chat_model: qwen3:30b-instruct
  ollama_instances:
    - id: default
      name: Default
      base_url: http://my-ollama-host:11434
```

If an Ollama server asks for an API key, give the key with the server's address:

```yaml
llm:
  ollama_api_keys:
    https://ollama.example.com: your-key
```

Every call to that server then sends the key as a bearer token. No other server gets it: scheme, host and port must match the `base_url` of the instance. A key is not sent over plain `http://` to a host on the internet; the call fails and says so. Use `https://` there. On this computer and in a private network, `http://` works. If `HTTP_PROXY` is set, such a call goes through the proxy, and the proxy can read the key: name the server in `NO_PROXY`, or use `https://`.

To take a key out, delete its line, or save an empty value for the address.

From the environment, set `CHAOSCYPHER_LLM__OLLAMA_API_KEYS` to a JSON object (`{"https://ollama.example.com": "your-key"}`), for the server and its workers. It then takes the place of all keys in `settings.yaml`; an empty object (`{}`) changes nothing. Or set `OLLAMA_API_KEY` to the key alone. That works while all enabled instances are one server. With several servers it is not sent, because it does not say whose key it is.

For multi-GPU setups, add additional instances and the load balancer will
distribute requests across them:

```yaml
llm:
  ollama_instances:
    - id: gpu-1
      name: Primary GPU
      base_url: http://192.168.1.10:11434
    - id: gpu-2
      name: Secondary GPU
      base_url: http://192.168.1.11:11434
  ollama_load_balancing: round_robin   # round_robin | least_loaded | random
```

Ollama URLs are configured via `ollama_instances`. Each instance is a separate
backend; the load balancer selects one per request.

An instance that times out or cannot be reached is left out, and the others take
its requests. It is asked again after `llm.ollama_unhealthy_recheck_seconds` (30)
and comes back when it answers. Saving the settings does not bring it back early,
unless its `base_url` changed.

When you change or remove an instance, the requests it is working on finish first.
The other instances go on working meanwhile.

### OpenAI

```yaml
llm:
  chat_provider: openai
  openai_api_key: sk-...
  openai_chat_model: gpt-4.1
```

`openai_base_url` points the OpenAI provider at any OpenAI-compatible server. To send extra
HTTP headers with every chat request (for example a routing header a local proxy reads), set
`openai_default_headers`:

```yaml
llm:
  openai_default_headers:       # Extra headers on every OpenAI chat request; empty sends none
    X-Example-Route: local
```

From the environment, give a JSON object:
`CHAOSCYPHER_LLM__OPENAI_DEFAULT_HEADERS='{"X-Example-Route": "local"}'`. The values are treated
as secrets: the Settings page, `chaoscypher config show` and the diagnostic bundle show each
header's name with its value masked, and logs name the headers only. A name must be an HTTP token
(letters, digits and `` !#$%&'*+-.^_`|~ ``, no spaces, colons or line breaks), a value must not hold a
line break, and `Authorization` is refused, since the client sends it from `openai_api_key`. The
headers go to the chat, extraction and import-summary calls; OpenAI embeddings are configured
separately under `embedding` and do not get them.

### Anthropic

```yaml
llm:
  chat_provider: anthropic
  anthropic_api_key: sk-ant-...
  anthropic_chat_model: claude-sonnet-4-5
```

### Gemini

```yaml
llm:
  chat_provider: gemini
  gemini_api_key: ...
  gemini_chat_model: gemini-2.5-pro
```

### LLM Behavior

```yaml
llm:
  ai_temperature: 0.0           # Chat temperature (0.0-2.0); 0 = the same answer to the same question
  extraction_temperature: 0.0   # Extraction temperature; 0 = the same document gives the same graph
  seed: 42                      # Sampling seed sent with every request (null: vary per request)
  ai_max_tokens: 65536          # Max output tokens
  ai_context_window: 8192       # Context window size
chat:
  regenerate_temperature: 0.7   # Regenerate decodes at max(ai_temperature, this), with a new seed
```

Decoding is pinned by default: temperature 0 and a fixed seed for both chat and extraction. The
same document always extracts to the same graph, and the same grounded question gets the same
answer with the same citations, which is what makes re-imports, retries and caching free of
surprises. Raise `ai_temperature` if you want variety in chat answers; extraction has no reason to
sample. Only Ollama honours the seed today; hosted providers decode at the temperature alone.

Regenerating an answer asks for a different one, so a regeneration decodes at
`chat.regenerate_temperature` (or `ai_temperature`, whichever is higher) with a new seed for each
regeneration. The first answer and every ordinary turn keep the pinned decoding. The regenerated
message records the temperature and seed it was decoded with.

```yaml
cache:
  dir: null                     # Where the cache files live; null = <data_dir>/cache/llm
  model_build_timeout: 5.0      # Seconds an Ollama server has to say which model build it serves
  completions:
    enabled: true               # Serve and store pinned chat and extraction answers
    max_bytes: 2147483648       # 2 GB; the least recently used entries go first past it
  embeddings:
    enabled: true               # Serve and store embedding vectors
    max_bytes: 2147483648
```

The cache keeps pinned completions (temperature 0, plus a seed on Ollama) and every embedding, so
the same input to the same model build is answered from disk the second time. Sampled decoding
(a raised `ai_temperature`, a regeneration) is never cached, and a hosted provider's answer is
cached as the first answer seen, flagged unseeded, since hosted models do not honour the seed. See
[Cache](./cache.md).

```yaml
llm:
  client_max_retries: null      # Retries a cloud client (OpenAI, Anthropic, Gemini) makes inside one call
```

`client_max_retries` is how many times the OpenAI, Anthropic or Gemini client retries inside one
call; `null` (the default) keeps the library's own default, and `0` means one try. Ollama ignores
it. The one-line summary written at import always uses `0`, whatever this says, so a slow or
failing model costs one call and no more (see [Source Processing](#source-processing)).

### Spend Caps

Two opt-in token caps protect cloud-provider operators against runaway extraction spend. Both default to `null` (disabled):

```yaml
llm:
  max_tokens_per_source: null   # Max total tokens (input + output) one source may consume during extraction
  max_tokens_per_day: null      # Max total tokens per UTC day, per database
```

Once a cap is reached, the next LLM call fails permanently with `LLMSpendCapExceededError` — the source is marked failed instead of continuing to bill. The per-source counter is tracked in memory per worker; the daily counter is persisted in the database (`llm_daily_spend` table), so worker restarts cannot reset it. The daily window rolls over at UTC midnight. Chat counts toward the daily cap call by call, including retries, the calls its tools make and calls that failed on the way; a call the provider refused outright (no connection, a rejected key, an unknown model, a rate limit) counts nothing. A turn that reaches the cap stops, says so in place of an answer, and the next question is refused.

With a daily cap set, a total that cannot be read (a locked or damaged database) stops the call too, with the reason; background work is tried again. Tokens that could not be written stay in memory, count toward the cap and are written with the next call.

## Chunking

Controls how documents are split into chunks for indexing and extraction.

Three knobs cover most tuning needs:

```yaml
chunking:
  small_chunk_size: 900         # Target chunk size in characters (~225 tokens)
  small_chunk_overlap: 150      # Overlap between consecutive chunks (~16%)
  group_size: 4                 # Chunks per extraction group sent to the LLM
```

| Setting | Default | Description |
|---------|---------|-------------|
| `small_chunk_size` | `900` | Target size of each chunk in characters. Larger chunks give the LLM more context per call; smaller chunks improve RAG retrieval precision. |
| `small_chunk_overlap` | `150` | Characters of overlap between consecutive chunks (~16%). Prevents entities from being split across chunk boundaries. |
| `group_size` | `4` | How many small chunks are grouped together for a single LLM extraction call. Higher = more context per call (better relationship discovery); lower = faster and cheaper. |

Three pairs must agree, or the settings refuse to load with an error naming the pair: `small_chunk_overlap` must be below `small_chunk_size`, `small_chunk_size` must not exceed `max_chunk_size` (raise `max_chunk_size`, an advanced knob below, when you raise the chunk size past 1100), and `group_overlap` must be below `group_size`.

<details>
<summary>Advanced chunking knobs</summary>

```yaml
chunking:
  min_chunk_size: 100           # Don't create chunks smaller than this
  max_chunk_size: 1100          # Hard upper limit per chunk
  respect_boundaries: true      # Break at sentence/paragraph boundaries
  group_overlap: 1              # Overlap between consecutive groups (sliding window)
```

| Setting | Default | Description |
|---------|---------|-------------|
| `min_chunk_size` | `100` | Minimum chunk size. Chunks smaller than this are merged with the next chunk. Prevents tiny trailing chunks that add noise. Set to `0` to disable coalescing. |
| `max_chunk_size` | `1100` | Hard upper limit. Chunks are split before this size even if it would break a sentence. |
| `respect_boundaries` | `true` | When True, the chunker tries to break at sentence or paragraph boundaries rather than mid-word. Recommended. |
| `group_overlap` | `1` | Groups use a sliding window with this many chunks of overlap. 0 = non-overlapping groups; 1 (default) = each group shares one chunk with the previous. |

</details>

## Embeddings

Without a choice of yours, embeddings are made locally on the CPU using [sentence-transformers](https://www.sbert.net/); that needs no API key, and no network once the model is downloaded. Ollama, OpenAI and Gemini can make them instead. The setup wizard sets this too: when you choose Ollama for chat, it proposes an embedding model that runs on Ollama (see [`chaoscypher setup`](../reference/cli/setup.md)).

```yaml
embedding:
  provider: local              # local | ollama | openai | gemini
  model: Qwen/Qwen3-Embedding-0.6B  # HuggingFace model ID (local) or provider model name
  openai_api_key: null         # Only ever sent to the OpenAI endpoint
  gemini_api_key: null         # Only ever sent to the Gemini endpoint
  ollama_api_base: null        # Custom endpoint, one per provider:
  openai_api_base: null
  gemini_api_base: null
  ollama_instance_id: default  # Ollama instance for embedding
  ollama_num_ctx: null         # Context window in tokens; null = 4096, raised when needed
```

| Setting | Default | Description |
|---------|---------|-------------|
| `provider` | `local` | Embedding provider: `local`, `ollama`, `openai`, or `gemini` |
| `model` | `Qwen/Qwen3-Embedding-0.6B` | HuggingFace model ID (local) or provider model name |
| `openai_api_key`, `gemini_api_key` | `null` | API key of that provider, independent from the chat key. Switching provider keeps each key with its own provider |
| `ollama_api_base`, `openai_api_base`, `gemini_api_base` | `null` | Custom endpoint of that provider; it receives that provider's key |
| `ollama_instance_id` | `default` | Ollama instance to use for embedding |
| `ollama_num_ctx` | `null` | Context window in tokens for Ollama's embedding model. Empty means 4,096, which holds any normal chunk; a longer text raises it, up to what the model can read. A number you set is used as it is and never raised; use this setting instead of a `num_ctx` in a Modelfile or `OLLAMA_CONTEXT_LENGTH`, which this one replaces. A text that does not fit is not cut: it gets no vector, and you are told. In this file and the API only, not on the settings page |

With `ollama_num_ctx` empty, the web app and the worker each raise the window on their own. If many of your texts are longer than 4,096 tokens, the two can ask for different sizes in turn, and Ollama loads the model again each time. Set `ollama_num_ctx` to a size that holds your longest text (8192, for example), and it stays loaded.

Earlier versions had one `api_key` and one `api_base` for whichever provider was active. A settings file that still has them keeps working: both go to the provider named in the same file. A key stored beside `local` or `ollama` goes to Gemini when it starts with `AIza`. Any other one says nothing about whose it is, so it is not used. The first settings save takes it out of the file and keeps the old file as `settings.yaml.before_embedding_keys_<UTC timestamp>`, readable by its owner only; the log names it. Set the key again under its provider's name, then delete that copy.

The model downloads automatically on first real use (after setup) and is cached at `data/models/embeddings/`. Subsequent runs load from cache. A fresh install makes no HuggingFace calls until then; set `embedding.allow_model_download: true` to enable eager warmup at startup instead.

## Search

```yaml
search:
  enable_vector_search: true          # Enable semantic search
  vector_dimensions: 1024             # Embedding dimensions
  min_similarity_threshold: 0.55      # Minimum similarity for results
  enable_rerank: true                 # Re-rank results for relevance
  rerank_model_name: Alibaba-NLP/gte-reranker-modernbert-base
```

## Chat

Tool-calling limits and the tool-approval gate for chat, under the `chat` settings group. These apply to every chat surface — web UI, CLI, and the REST API — via the shared chat tool loop.

```yaml
chat:
  max_tool_iterations: 10             # Rounds of tool calling before forcing a final answer
  max_total_tool_calls: 25            # Total tool calls across all iterations
  max_tools: 15                       # Tools offered to the model per chat
  tool_approval: never-ask            # always-ask | ask-on-write | never-ask
  tool_approval_timeout_seconds: 120  # Unanswered approval requests are denied after this
```

| Setting | Default | Description |
|---------|---------|-------------|
| `max_tool_iterations` | `10` | Maximum rounds of tool calling before the model is forced to produce a final response. |
| `max_total_tool_calls` | `25` | Maximum total tool calls across all iterations of one message. |
| `max_tools` | `15` | Maximum tools included per chat (prevents context overflow). |
| `tool_approval` | `never-ask` | `always-ask` requires confirmation for every tool call; `ask-on-write` only for mutating tools (the `chat.mutating_tools` list — create/update/delete node, edge, and template operations, add/remove document, extraction finalization); `never-ask` runs tools automatically. |
| `tool_approval_timeout_seconds` | `120` | How long a pending tool call waits for an approval decision before being denied (fail-closed). Applies to `always-ask` and `ask-on-write`. |

In the CLI, approval surfaces as a `y/N` prompt — pressing Enter (or EOF) denies, fail-closed. While a tool call waits for a decision, the loop polls every `intervals.chat_approval_poll_ms` milliseconds (default `500`, minimum `50`) — one of several polling knobs in the `intervals` settings group. See [Chat — Tool Approval](../user-guide/chat.md#tool-approval) for the workflow.

## Source Processing

```yaml
source_processing:
  auto_extract_entities: true                    # Auto-start extraction after indexing
  source_processing_analysis_depth: full         # full | quick
  entity_deduplication_mode: semantic            # exact | semantic
  dedup_require_type_compatibility: true         # merge same-name entities of one core type only
  summary_max_chars: 300                         # Longest summary a document keeps; the model is asked for at most 160
  import_summaries: true                         # Write a one-line summary of each imported document
  import_summary_timeout_seconds: 60             # The one summary call's time limit; never retried
  import_summary_input_chars: 12000              # How much of the document's opening the model reads
  import_summary_max_tokens: 120                 # The most tokens the model may reply with
```

**Document summaries.** When a model is configured, each document you add (from the web UI, the API, the CLI or
MCP `add_document`) gets a one-line summary written by that model once it is indexed:
one call, cut off after `import_summary_timeout_seconds`, never retried, and with no fallback
text. When the call fails or times out, the document is indexed as usual and has no summary.
With no model configured, no summary is written. Set `import_summaries: false` to turn them
off; `chaoscypher source summarize --missing` writes the missing ones later (it runs whatever
this switch says). Package imports and `compose build` never call a model for a summary.
`summary_max_chars` (at least `40`) caps every summary, whether typed or model-written; a longer
typed summary is refused. The model is asked for at most 160 characters, so a higher cap gives typed
summaries more room and does not make model-written ones longer. See [Sources — Summaries](../user-guide/sources.md#summaries).

:::note[Deprecated: `source_processing_max_file_size_gb`]

`source_processing.source_processing_max_file_size_gb` was the legacy file-upload cap. As of 2026-05-06 it is **deprecated and no longer honored** — the upload pipeline (file uploads, URL fetches, MCP) now reads `batching.max_upload_bytes` exclusively (see below). Remove the deprecated key from your `settings.yaml` to silence the startup warning; the cap is now uniform across entry paths.

:::

## Extraction

Extraction quality knobs — relationship caps such as `max_relationship_ratio`, and the size of the known-entities list each Pass 1 call is shown (`known_entities_limit`) — live in the separate `extraction` settings group (not under `source_processing`; writing them there fails strict validation):

```yaml
extraction:
  known_entities_limit: 80         # Named entities so far shown to each Pass 1 call
```

| Setting | Default | Description |
|---------|---------|-------------|
| `known_entities_limit` | `80` | How many of the source's named entities so far (name, type, aliases, ties) each [Pass 1](../architecture/extraction-pipeline/entity-extraction.md#per-chunk-2-pass-extraction) entity call is shown, ranked by how many earlier groups cite them, so a later passage's "the count" or "the regiment" resolves to the entity the earlier groups named. Range 0–400; `0` shows none and turns the crossed-name guards off (the two checks that drop an alias naming a different listed entity, and demote a listed name the passage's cited sentences do not support back to the phrase they write), and with them the relationship rule that flags an edge `known_endpoint_not_named` when a listed entity is written there only by a title or kinship word. |

### Filtering-mode knobs

The [filtering mode](../reference/filtering-modes.md) you pick at
upload time selects a preset bundle. The three `extraction` knobs that
actually move with the slider are wired through to the extraction pipeline:

| Knob | Range | Effect |
|------|-------|--------|
| `loop_max_entity_count` | 25–200 | The number of entities in one answer from which it is checked for entities written again. Only an answer that repeats itself is stopped, so stricter modes catch a loop earlier and cut nothing else. |
| `semantic_dedup_threshold` | 0.85–0.99 | Cosine-similarity bar for merging two entities semantically. Lower = more aggressive merging. |
| `minimum_alias_length` | 1–3 | Drops short aliases (`AI`, `ML`) in stricter modes to keep the alias index focused on full names. |

These were defined on the settings model for some time but were silently
ignored pre-W4. As of May 2026 every preset's value reaches the
extraction pipeline, so changing the filtering mode produces
distinguishable extraction results.

The filtering mode (or the domain) decides all three. The `extraction` settings of the
same names are used only where neither gives a value, so setting them in `settings.yaml`
does not change an import. See the [Filtering Modes](../reference/filtering-modes.md) reference for the full
preset matrix.

## Upload Limits

Upload routes (`POST /sources`, `POST /sources/batch`, `POST /lexicon/upload`, `POST /exports/import`) are exempted from the per-route body cap and gated by `max_upload_bytes` only. Everything else is gated by `max_request_body_mb`.

- `batching.max_upload_bytes` (default **5 GB**) — application-layer cap enforced during streaming for file uploads (`POST /sources`, `POST /sources/batch`), URL fetches (`POST /sources/url`), package uploads (`POST /lexicon/upload`), and CCX imports (`POST /exports/import`). This is the single source of truth for "how big can one upload be."
- `batching.max_request_body_mb` (default **128 MB**) — outer HTTP body limit for **non-upload** routes. The body-size middleware skips this check on the four upload paths above.
- nginx `client_max_body_size` — rendered from `max_upload_bytes` (with a tight `1m` default at the server level and `{{ max_upload_bytes }}` on the upload locations).

To raise the upload size, increase **`max_upload_bytes`** in `settings.yaml`:

```yaml
batching:
  max_upload_bytes: 5368709120  # 5 GB (in bytes) — unified file + URL cap
  max_request_body_mb: 128      # 128 MB (in MB) — outer body limit for non-upload routes
  max_upload_files: 20          # Max files per batch upload
```

The nginx `client_max_body_size` limits are rendered automatically from `batching.max_upload_bytes` at container start — restart the container after changing the setting. Manual edits to `nginx-http.conf`/`nginx-https.conf` are overwritten on the next start, so the setting is the single source of truth for both layers.

## Queue

Valkey connection for the background job queue.

```yaml
queue:
  queue_host: 127.0.0.1
  queue_port: 6379
  queue_database: 0
```

## Logging

### Runtime Log Level

The log level can be changed at runtime from the web UI or API — no restart required. The change propagates to all processes (Cortex and Neuron) via Valkey pub/sub.

<Tabs>
<TabItem value="web-ui" label="Web UI">


Open **Settings** > **Logs** and select a log level from the dropdown.

</TabItem>
<TabItem value="api" label="API">


```bash
# Get current level
curl http://localhost/api/v1/settings/logging/level

# Change level
curl -X POST http://localhost/api/v1/settings/logging/level \
  -H "Content-Type: application/json" \
  -d '{"level": "DEBUG"}'
```

</TabItem>
</Tabs>


Available levels: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`.

### Container Logs

In the all-in-one container, the **Logs** tab (Settings page) shows real-time merged logs from all services — Cortex, Neuron, Nginx, and Valkey — with color-coded rendering and service labels.

### Diagnostics Export

Export a diagnostic bundle for troubleshooting:

<Tabs>
<TabItem value="web-ui" label="Web UI">


Open **Settings** → **Logs** and click **Export Diagnostic Bundle**.

</TabItem>
<TabItem value="cli" label="CLI">


```bash
chaoscypher diagnostics
```

</TabItem>
<TabItem value="api" label="API">


```bash
curl http://localhost/api/v1/diagnostics/export -o diagnostics.zip
```

</TabItem>
</Tabs>


The ZIP file includes system info, database statistics, sanitized settings (secrets masked), log files, queue stats, and service status.

## Environment Variables

### Any setting from the environment

Every setting can be set with a variable named after its place in `settings.yaml`: `CHAOSCYPHER_`, then the
group, then the key, with two underscores between the levels. It wins over `settings.yaml`.

```bash
CHAOSCYPHER_LLM__CHAT_PROVIDER=openai                # llm.chat_provider
CHAOSCYPHER_SEARCH__MIN_SIMILARITY_THRESHOLD=0.5     # search.min_similarity_threshold
CHAOSCYPHER_CACHE__COMPLETIONS__ENABLED=false        # cache.completions.enabled
CHAOSCYPHER_SECURITY__ALLOWED_HOSTS='["localhost"]'  # a list of texts: JSON
CHAOSCYPHER_GRAPH__INVERSE_RELATIONSHIP_MAP='@json {"owns": "owned_by"}'  # a map, or a list of maps: @json first
```

- **Lists and maps.** A list takes the place of the list in `settings.yaml`. The entries of a map with `@json` are
  added to those in `settings.yaml`, and win where both have one. Without `@json`, a map or a list of maps, such as
  `llm.ollama_instances`, stops the app from starting. Two maps also take plain JSON, which then takes the place of
  the whole map in the file: `llm.ollama_api_keys` and `llm.openai_default_headers`.
- **Texts of digits only**, such as a password or a key, need double quotes inside the value: `'"12345678"'`.
  Without them the value is read as a number and the app does not start.

In a container the variable must reach the container itself. With `docker run`, pass `-e NAME=value`. With compose,
add it to the service's `environment:` list; a line in `.env` alone does nothing for a variable the compose file
does not name. In that list the quotes go around the whole entry: quotes around the value alone become part of it.

```yaml
environment:
  - 'CHAOSCYPHER_SECURITY__ALLOWED_HOSTS=["localhost"]'
  - 'CHAOSCYPHER_GRAPH__INVERSE_RELATIONSHIP_MAP=@json {"owns": "owned_by"}'
```

### Variables of the Docker services

**Application:**

| Variable | Default | Description |
|----------|---------|-------------|
| `PYTHONUNBUFFERED` | `1` | Ensure proper log output |
| `PYTHONPATH` | `/app` | Module resolution |
| `QUEUE_HOST` | `127.0.0.1` | Valkey hostname. The multi-container compose files set `valkey.chaoscypher.internal.`, with the dot at the end |
| `QUEUE_PORT` | `6379` | Valkey port |
| `QUEUE_DB` | `0` | Valkey database number |
| `QUEUE_PASSWORD` | Auto-generated | Valkey password (auto-generated on first container start, stored in `/data/secrets/queue_password`) |
| `VITE_API_URL` | `http://cortex.chaoscypher.internal:8080` | Frontend API target |
| `USE_JSON_LOGGING` | `false` | JSON logs for production |
| `LOG_LEVEL` | `INFO` | Logging level |

**Infrastructure (all-in-one container only):**

| Variable | Default | Description |
|----------|---------|-------------|
| `NGINX_LOGLEVEL` | `warn` | Nginx error log level |
| `NGINX_ACCESS_LOG` | `off` | Nginx access log on/off |
| `VALKEY_LOGLEVEL` | `warning` | Valkey log level |
| `SUPERVISOR_LOGLEVEL` | `warn` | Supervisord log level |

**Deployment (compose):**

These knobs are read by `packages/docker/docker-compose.yml` when starting the all-in-one container. Set them in a `.env` file next to the compose file (see `packages/docker/.env.example`) or in your shell:

| Variable | Default | Description |
|----------|---------|-------------|
| `CHAOSCYPHER_BIND` | `0.0.0.0` | Address the repo's `docker-compose.yml` publishes the ports on: `127.0.0.1` (set in `.env.example`) for this computer only, `0.0.0.0` for your home network too. With a plain `docker run`, say it in `-p` (`-p 127.0.0.1:80:80`). |
| `CHAOSCYPHER_PUBLISHED_ON` | `CHAOSCYPHER_BIND` | Tells the app where the ports are published, because a container cannot see it. With a loopback address the setup asks for no [setup code](./first-login.md#the-setup-code). It opens and closes nothing. Compose sets it; with `docker run`, add `-e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1`. |
| `CHAOSCYPHER_SETUP_CODE` | (empty) | A setup code of your own, 10 characters or more, in place of the made one. |
| `CHAOSCYPHER_ALLOWED_HOSTS` | (empty) | Comma-separated names the app answers to; any other gets a `421`. With *Let other computers on my home network reach this installation* ticked, addresses such as `192.168.1.20` need no entry. |
| `HOST_PORT_HTTP` | `80` | Host port mapped to the container's HTTP port. |
| `HOST_PORT_HTTPS` | `443` | Host port mapped to the container's HTTPS port. |
| `CHAOSCYPHER_ALLOW_USER_PLUGINS` | `1` | `0` turns off the plugins in the data directory; only built-in ones load. See [Plugin Trust](../security/plugin-trust.md). |
| `QUEUE_PASSWORD` | (empty) | Valkey password. Empty: made on the first start and kept in `/data/secrets/`. |
| `SUPERVISOR_PASSWORD` | (empty) | Password of the container's process manager. Empty: made on the first start and kept in `/data/secrets/`. |
| `INCLUDE_MEDIA` | `0` | Build option, read when the image is built from the repository: `1` adds Tesseract and ffmpeg (about 400 MB). |
| `CHAOSCYPHER_DATA_DIR` | `/data` | Data directory inside the container. Fixed to `/data` by the compose file; must match the volume mount path. |
| `MEM_LIMIT` | `4g` | Container memory limit. Raise to `8g`–`16g` for heavy ingest workloads. |
| `CPU_LIMIT` | `4` | Container CPU limit. |
| `CHAOSCYPHER_STOP_GRACE_PERIOD` | `60s` | How long Docker waits on shutdown before force-killing the container. Must cover the in-app shutdown grace periods (`shutdown.*` in `settings.yaml`): the longer of the worker's and Cortex's, plus Valkey's, plus 15 seconds. |
| `INCLUDE_MEDIA` | `0` | Build argument: `1` builds the image with the media tools. Takes effect on the next build. |
| `CHAOSCYPHER_ALLOW_USER_PLUGINS` | `1` | Whether plugins in the data directory are loaded. `0` turns them off. |
| `QUEUE_PASSWORD` | (empty) | Valkey password. Empty: made on first start and kept in `/data/secrets/queue_password`. |
| `SUPERVISOR_PASSWORD` | (empty) | Password of the container's process supervisor. Empty: made on first start and kept in `/data/secrets/supervisor_password`. |

### Rate Limiting

Rate limiting is **enabled by default**. To disable it (e.g., for local/single-user development), set `enabled: false` under the `rate_limit` key in your `settings.yaml`:

```yaml
rate_limit:
  enabled: false
```

When disabled, the orchestration renderer omits all `limit_req_zone` and `limit_req` directives from the rendered nginx config. A container restart is required after changing this setting.

When enabled, the following rate limits apply:

| Zone | Path | Rate | Burst |
|------|------|------|-------|
| Auth | `/api/v1/auth/login` (exact match only) | 5 r/m | 5 |
| Uploads | `/api/v1/sources` (and `/batch`, `/url`), `/api/v1/exports/import`, `/api/v1/lexicon/upload` | 10 r/s | 5 (fixed) |
| Mutations | POST/PUT/PATCH/DELETE on all other `/api/*` paths | 10 r/s | 20 (nodelay) |
| General API | `/` (catch-all) | 100 r/s | 50 |
| Static assets | `/assets/` | No limit | — |

The auth zone is **per minute**, not per second: the renderer expresses the configured per-window budget as `r/m` (`login_max_requests` requests per `login_window_seconds`, defaulting to 5 per 60 s). Only that exact-match location is limited — `/api/v1/auth/setup`, `/api/v1/auth/status` and `/api/v1/auth/logout` carry no `limit_req` directive. For the setup, Cortex counts wrong [setup codes](first-login.md#the-setup-code) itself (`setup_max_requests` per `setup_window_seconds`, 10 per 60 s), whether or not rate limiting is on in nginx.

Rate limits are per client IP. These zones are also tunable under `rate_limit` in `settings.yaml` (e.g. `login_max_requests`, `api_general_max_requests`, `uploads_max_requests`, `mutations_max_requests`, `mutations_burst`). The upload endpoints are governed only by the Uploads zone — the Mutations settings do not apply to them — and their burst of 5 is not configurable. Keep rate limiting on if you expose Chaos Cypher to the internet or untrusted networks.

## Worker Configuration

Workers can be configured separately via `workers.yaml` (optional, requires restart):

```yaml
llm_worker:
  max_concurrent: 1       # Concurrent LLM jobs
  max_tries: 5            # Max attempts for LLM jobs
  timeout: 3600           # Job timeout in seconds (default: 1 hour)

operations_worker:
  max_concurrent: 8       # Concurrent operation jobs
  max_tries: 5            # Max attempts for operations
  timeout: 3600           # Job timeout in seconds (default: 1 hour)
```

## MCP Server

Settings for the built-in [Model Context Protocol](https://modelcontextprotocol.io/) server that enables AI assistant integration.

```yaml
mcp:
  mode: read              # "read" or "write"
  profile: full           # "full" or "memory"
  tools: []               # allowlist of tool names; empty serves the whole profile
  auto_extract: false     # Run entity extraction after document upload
```

| Setting | Default | Description |
|---------|---------|-------------|
| `mode` | `read` | Tool access level. `read` exposes 27 read tools (search/query, `list_nodes`, `list_documents`, the memory read tools and the self-benchmark tools). `write` exposes all 47 tools — adding 20 write-only tools for create, update, delete, document tagging, document and site import, and client-driven extraction. |
| `profile` | `full` | The served tool profile. `full` is every tool of the mode; `memory` is the memory tools (`recall`, `list_memories`, `digest` and `facts` in read mode, plus `remember` and `forget` in write mode), the short list an agent memory client needs. |
| `tools` | `[]` | An allowlist of tool names narrowing the profile. Empty serves the whole profile; a name that is not a registered tool, or not in the chosen profile, is a configuration error; in read mode a write-only name is not served. |
| `auto_extract` | `false` | Automatically run entity extraction after indexing documents uploaded via MCP. |
| `memory` | | The memory tools' own settings, listed in [Agent Memory](../user-guide/memory.md#settings). |

The memory tools have their own keys under `mcp.memory`, listed in [MCP Server — Memory settings](../user-guide/mcp.md). See [MCP Server](../user-guide/mcp.md) for setup and usage details.

## Local Auth

Single-user authentication settings live under the `local_auth` group:

```yaml
local_auth:
  cookie_name: cc_session
  cookie_ttl_seconds: 2592000   # 30 days, sliding
  # cookie_secure: true         # Usually leave unset — auto-resolved at boot (see below)
```

| Setting | Default | Description |
|---------|---------|-------------|
| `cookie_name` | `cc_session` | Session cookie name. |
| `cookie_ttl_seconds` | `2592000` | Session cookie lifetime in seconds (30 days, sliding). |
| `cookie_secure` | auto | `Secure` flag on the session cookie. When not set explicitly, it is auto-resolved at boot: `true` if TLS certificate files are present in `tls.cert_dir`, `false` on plain-HTTP deployments. Saving settings does not store the resolved value; versions before this one did, so if `settings.yaml` has a `cookie_secure` line you did not write, remove it. Set it to `true` explicitly when TLS terminates at a reverse proxy that doesn't expose certs to the container (see [Production Deployment](./production.md)). |

The credential files are derived from the data dir rather than configured directly: the operator password hash and hashed API keys live in `<data_dir>/credentials.json`, and the session HMAC secret in `<data_dir>/secrets/session_secret`. `local_auth.credentials_path` / `local_auth.session_secret_path` can override the locations but normally follow `CHAOSCYPHER_DATA_DIR`. None of this is inside `app.db` — see [Backup and Restore](./backup-restore.md#full-disaster-recovery).

## HTTPS / TLS

The all-in-one container auto-detects TLS certificates and switches to HTTPS:

1. Place your certificate and key at `/data/secrets/tls/server.crt` and `/data/secrets/tls/server.key`
2. Restart the container
3. Nginx automatically enables HTTPS with HTTP→HTTPS redirect

The container checks for certificates on every startup — no configuration flag needed. Remove the cert files to revert to HTTP.

## All Settings Groups

For a complete reference of all available settings and their defaults, see the settings class definitions in `packages/core/src/chaoscypher_core/settings.py` (LLM, embedding, chunking, search, source processing) and `packages/core/src/chaoscypher_core/app_config/__init__.py` (top-level settings, queue, rate limiting, auth).

| Group | Key Settings |
|-------|-------------|
| **llm** | Provider selection, model names, API keys, temperature, token limits |
| **mcp** | MCP server mode, the served profile and tool allowlist, document processing behavior, and the memory tools' settings |
| **queue** | Valkey connection details |
| **chunking** | Chunk sizes, overlap, boundary handling |
| **search** | Vector search, re-ranking, similarity thresholds |
| **graphrag** | GraphRAG search and chat-context levers, and the profiles that bind them to a chat model |
| **graph** | Graph commit configuration, including the post-commit identity resolver |
| **embedding** | Embedding provider, model, keys and endpoints (the vector size is `search.vector_dimensions`) |
| **source_processing** | Extraction behavior, deduplication, quality controls |
| **extraction** | Extraction quality knobs — when an answer is checked for repetition, dedup thresholds, relationship caps, the Pass 1 known-entities limit |
| **export** | Package metadata for CCX exports |
| **lexicon** | Lexicon Hub connection settings |
| **paths** | Data directory structure |
| **timeouts** | API, worker, and health check timeouts |
| **ports** | Service ports |
| **batching** | Upload limits, embedding batches, processing batches |
| **pagination** | Page sizes and limits |
| **cors** | Cross-origin request settings |
| **local_auth** | Single-user auth: cookie settings, credential file paths |
| **rate_limit** | Auth endpoint rate limits, nginx zone limits, and the master `enabled` toggle |
| **retries** | Retry counts for various operations |
| **backoff** | Exponential backoff configuration |
| **analysis** | How much of a document the `quick` extraction depth reads |
| **chat_context** | Chat context window and history limits |
| **cache** | LLM response and embedding caches: enabled flags, size caps, directory |
| **chat** | Chat tool-loop limits (`max_tool_iterations`, `max_total_tool_calls`), tool approval mode/timeout, mutating-tool list |
| **intervals** | Frontend/backend polling intervals, incl. `chat_approval_poll_ms` |
| **services** | Number of web server processes (`uvicorn_workers`) |
| **workers** | Operations-queue concurrency and the worker's health-report interval |
| **priorities** | Queue priority levels (interactive, background, default) |
| **queue_recovery** | Worker heartbeat TTLs and queue reconcile intervals |
| **source_recovery** | Stalled-source detection, recovery attempts, orphan cleanup retention |
| **backup** | Database backup toggle, interval, retention count, directory |
| **database** | SQLite timeouts, cache, connection pool, commit retries |
| **shutdown** | Graceful shutdown drain windows for workers, Cortex, Valkey, and Docker |
| **health_monitor** | Health checks, disk and error-rate thresholds, conditional auto-pause |
| **tls** | Certificate directory/filenames and Nginx config paths (all-in-one container) |
| **security** | Who may reach the installation: `network_access` (`this_computer` or `home_network`; `unanswered` on installations from before the question), `allowed_hosts` and `allow_external_access` |
| **logs** | Logging service: known services, max log lines |
| **workflows** | Workflow engine recursion depth and step retry delays |
| **web** | Web-fetch timeouts, redirects, content-type detection, the User-Agent, and site-import politeness (crawl delay and its cap, concurrency, robots.txt, page and depth caps, the run length, the title length, the sitemap and document-size caps, the preview's time, page, sitemap and size budget and its debounce); the full table is in [Import a Docs Site](../user-guide/site-import.md#politeness-and-limits) |
| **graph_snapshot** | Graph snapshot staleness thresholds |
| **pause** | Pause-operation limits |
| **quality** | Quality dashboard tuning |
| **cli** | CLI defaults: API port, Ollama timeouts, page sizes |
| **benchmark** | Benchmark orchestration tunables |

:::warning Security defaults

A published port without an address (`-p 80:80`) is open to your whole network. Read the [self-hosted threat model](../security/self-hosted-threat-model.md) before exposing the service beyond loopback.

:::

## Context window knobs explained

Three settings describe "the context window", each with a distinct job:

| Setting | What it controls |
|---------|------------------|
| `llm.ai_context_window` | The token budget chat and extraction use when fitting prompts (history compaction, truncation warnings). |
| `llm.ollama_num_ctx` | The `num_ctx` value actually sent to the Ollama API. **Keep this equal to `ai_context_window` when using Ollama** — if it is smaller, Ollama silently drops the head of the prompt. The VRAM presets set both together. |
| `llm.openai_context_window` / `anthropic_context_window` / `gemini_context_window` | The cloud models' context limits, used for budget math when a cloud provider is selected. |

Separately, `llm.ai_max_tokens` limits the **output** length, bounded per cloud provider by `openai_max_output_tokens` / `anthropic_max_output_tokens` / `gemini_max_output_tokens` (the effective request limit is the smaller of the two).

## Ollama's batch size

`llm.ollama_num_batch` (default `512`, also in every VRAM preset) is the `num_batch` that each chat, extraction and vision request of the Ollama provider asks for. Without it Ollama picks a size when it loads the model, and the same model can answer differently at another size. Our model tests ask for 512, so keep it to get what they measure. A larger number can read long prompts faster and needs more VRAM. Leaving the field empty, or `null`, means 512.

Up to version 0.8 the built-in presets saved a larger number (1,536 to 4,096) that was never sent. Beside the name of its preset, such a number in `settings.yaml` is read as 512; the log then has the line `preset_batch_size_read_as_default` with the saved number, and the next save removes it from the file. To use that number, set it again: it is kept, and the preset's name is left out of the file, because the two together would be read as the old number. The same happens when you add only the preset's name beside such a number, or apply a preset of your own that has a built-in preset's name and its old number. The answer to the save says so.

## See also

- [API reference: Settings](../reference/api/settings.md) — read and update configuration at runtime via the REST API; VRAM presets, Ollama model management, and reset operations
