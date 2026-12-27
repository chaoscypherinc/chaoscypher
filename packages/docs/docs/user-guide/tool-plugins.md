---
id: tool-plugins
title: Tool Plugins
description: Workflow step implementations for Chaos Cypher's automation engine — built-in AI, data, logic, HTTP and template tools, with their parameters and outputs.
---

# Tool Plugins

Tool plugins are workflow step implementations for the automation system. Each tool defines its inputs, outputs, and execution logic.

## Built-In Tools

### AI Tools

| Tool ID | Name | Description |
|---------|------|-------------|
| `ai.prompt` | AI Prompt | Execute LLM prompts with chunking support for long text |
| `ai.extract_json` | Extract JSON | Structured data extraction using LLM with schema validation |
| `ai.generate_embedding` | Generate Embedding | Generate vector embeddings for text or entities (fails with a vector-search-off error while `search.enable_vector_search` is off) |
| `ai.vector_search` | Vector Search | Semantic similarity search across indexed content |

### Data Tools

| Tool ID | Name | Description |
|---------|------|-------------|
| `data.extract` | Extract Data | Extract nested data using dot notation paths |
| `data.merge` | Merge Data | Merge multiple objects with shallow or deep strategy |

### Logic Tools

| Tool ID | Name | Description |
|---------|------|-------------|
| `logic.conditional` | Conditional | Return one of two values, by a condition |
| `logic.loop` | Loop | Iterate over collections with optional limit |

### HTTP Tools

| Tool ID | Name | Description |
|---------|------|-------------|
| `http.request` | HTTP Request | Make HTTP requests with auth, headers, and SSRF protection |

### Template Tools

| Tool ID | Name | Description |
|---------|------|-------------|
| `templates.list` | List Templates | List available graph templates |

---

## Tool Configuration Reference

Each tool is used as a workflow step. The `configuration` object maps tool-specific parameters.

### ai.prompt

Execute LLM prompts with optional chunking for long documents.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `prompt` | string | Yes | | Main prompt text |
| `system_prompt` | string | No | | System prompt for the LLM |
| `context` | string | No | | Additional context text |
| `file_id` | string | No | | Optional file ID recorded in the output metadata |
| `output_format` | string | No | `"text"` | `"text"` or `"json"` |
| `temperature` | float | No | From settings | LLM temperature (0.0--2.0) |
| `max_tokens` | int | No | From settings | Max response tokens |
| `chunk_strategy` | string | No | `"none"` | `"none"`, `"quick"`, or `"full"` |
| `chunk_overlap` | int | No | From settings (`chunking.small_chunk_overlap`) | Character overlap between chunks |
| `thinking_mode` | string | No | | Override LLM thinking mode |

**Output:** `result` (string; the parsed value with `"json"`), `model` (string), `tokens_used` (int). With `"json"` an object's keys are also in the output itself, and the model and tokens are under `_metadata`.

### ai.extract_json

Structured data extraction from text using LLM with schema validation.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `text` | string | Yes | | Text to extract from |
| `json_schema` | object | Yes | | JSON Schema defining expected structure |
| `system_prompt` | string | No | Generic extraction prompt | System prompt |
| `user_instructions` | string | No | | Additional instructions |
| `temperature` | float | No | From settings (`llm.extraction_temperature`, 0) | Low temperature for consistency |
| `max_retries` | int | No | From settings | Retry count on validation failure |
| `max_tokens` | int | No | From settings (`llm.extraction_max_tokens`) | Max response tokens |
| `enable_quality_check` | bool | No | `true` | Validate output against schema |

**Output:** `extracted_data` (object matching schema), `_metadata` (object)

`_metadata.success` only says the data fits the schema: when `_metadata.truncated` is `true` as well, the model's answer was cut off and `extracted_data` is only the part that arrived, so raise `max_tokens` or give the step less text.

### ai.generate_embedding

Generate vector embeddings for text or graph entities.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `text` | string | One of these | Direct text to embed |
| `entity_id` + `entity_type` | string + string | One of these | Entity ID with type (`"node"` or `"edge"`) |

**Output:** `embedding` (array), `model` (string), `text` (string)

### ai.vector_search

Semantic similarity search across indexed content.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `query` | string | Yes | | Search query text |
| `template_id` | string | No | | Filter results by template |
| `limit` | int | No | 10 | Max results (1--100) |
| `threshold` | float | No | 0.7 | Min similarity score (0.0--1.0) |

**Output:** `nodes` (array of matching nodes, without their embedding vectors: `embedding` is `null`), `similarities` (array of scores)

### data.extract

Extract nested data from objects using dot notation paths.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source` | object | Yes | | Source object to extract from |
| `path` | string | Yes | | Dot notation path (e.g., `"user.name"`, `"items.0.title"`) |
| `default` | any | No | | Default value if path not found |

**Output:** `value` (any), `found` (boolean)

### data.merge

Merge multiple objects/dictionaries.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `objects` | array | Yes | | Objects to merge (later overrides earlier) |
| `strategy` | string | No | `"shallow"` | `"shallow"` (top-level) or `"deep"` (recursive) |

**Output:** `result` (merged object)

### logic.conditional

Evaluate a condition and return one of two values. Every step that depends on this one still runs.

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `condition` | any | Yes | Condition to evaluate |
| `if_true` | any | Yes | Value returned when condition is true |
| `if_false` | any | No | Value returned when condition is false |

A condition given as text compares values: `{{steps.step_1.output.count}} > 3`, `{{inputs.kind}} == 'tea'`, `{{inputs.n}} in [1, 2]`. Join comparisons with `and`, `or` and `not`, and put text in quotes; `true` and `false` are read as such. Text that is no such expression fails the step.

A reference is a value in the condition, never a part of its wording: text from a document cannot add a comparison, whatever quotes it holds. Compared with a number, text that is wholly a number counts as one (`5` from an event or a web response is above `3`); other text above or below a number fails the step. `in` looks for the value as it is. A condition that is one reference and nothing else may hold `true`, `false`, a number or nothing; any other text fails the step. Beside `and`, `or` and `not` the text `true`, `false`, `null` or a number counts the same as alone, and other text counts as true. Any other value counts as true unless it is empty, zero or null.

The builder of 0.8.0 and earlier saved a condition as rules (`{"field": …, "operator": …, "value": …}`). A step with such a condition fails and says so: write the condition as text.

**Output:** `result` (any), `branch_taken` (`"true"` or `"false"`), `condition_value` (boolean)

### logic.loop

Iterate over collections with optional iteration limit.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `collection` | array | Yes | | Collection to iterate over |
| `iterator_name` | string | No | `"item"` | Variable name for current item |
| `max_iterations` | int | No | Collection length | Max iterations |

**Output:** `results` (array of items), `iterations` (int)

### http.request

Make HTTP requests with security validation and timeout.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `url` | string | Yes | | Request URL (SSRF-validated) |
| `method` | string | No | `"GET"` | HTTP method (GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS) |
| `headers` | object | No | | Request headers |
| `body` | any | No | | Request body (string as raw, anything else sent as JSON) |
| `auth` | object | No | | `{ "type": "bearer"/"basic", "credentials": "..." }` |
| `timeout` | number | No | 60 | Request timeout in seconds (1--300) |

**Output:** `status` (int), `headers` (object), `body` (any), `success` (boolean)

A request that gets no answer, a status outside 200–299 (redirects are not followed) or an answer larger than `web.workflow_http_max_response_bytes` (10 MiB, unpacked), which is not read, fails the step, so its retries and `continue_on_error` apply.

### templates.list

List all graph templates with optional system template filtering.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `include_system` | bool | No | `true` | Include system templates |

**Output:** `templates` (array of template objects)

---

## Custom Tools

Chaos Cypher does not load tool plugins of your own today: files in `data/plugins/tools/` are ignored. The tools above are the ones a workflow can use. To add one, build it into Chaos Cypher itself, as [Building Tool Plugins](../developer-guide/building-tools.md) describes.

## See also

- [Architecture: Plugin System](../architecture/plugins.md) — how the registries find tool plugins and other plugin types
- [Developer guide: Building Tool Plugins](../developer-guide/building-tools.md) — full `BaseToolPlugin` interface, execution context reference, and testing patterns
