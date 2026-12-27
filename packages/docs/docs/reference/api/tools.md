---
title: Tools API
description: Manage system tools and user tool instances — list available workflow tools, create custom configurations with parameters and tags for use in automation workflows.
---

# Tools

Manage system tools and user-configured tool instances. System tools are built-in capabilities available to all users. User tools are personalized configurations of system tools with custom parameters and tags.

---

## System Tools

### List System Tools

```
GET /api/v1/tools/system
```

Returns all system tools with optional filters. The response contains summary data only -- use the detail endpoint for full input/output schemas.

```bash
curl "http://localhost/api/v1/tools/system?category=data&is_active=true"
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `category` | string | No | Filter by category |
| `is_active` | bool | No | Filter by active flag |

**Response** `200 OK`

```json
[
  {
    "id": "data.extract",
    "category": "data",
    "icon": "FilterAlt",
    "name": "Extract Data",
    "description": "Extract data from nested object using dot notation path",
    "version": "1.0.0",
    "is_active": true,
    "created_at": "2026-03-01T12:00:00",
    "updated_at": "2026-03-01T12:00:00"
  }
]
```

:::note

The list endpoint returns `SystemToolSummaryResponse` objects which exclude `input_schema` and `output_schema` for performance. Fetch a single tool to get the full schemas.

:::

### Get System Tool

```
GET /api/v1/tools/system/{tool_id}
```

Returns full details for a specific system tool, including input and output JSON schemas.

```bash
curl http://localhost/api/v1/tools/system/data.extract
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `tool_id` | string (path) | Yes | System tool ID |

**Response** `200 OK`

```json
{
  "id": "data.extract",
  "category": "data",
  "icon": "FilterAlt",
  "name": "Extract Data",
  "description": "Extract data from nested object using dot notation path",
  "input_schema": {
    "type": "object",
    "properties": {
      "source": {"description": "Source object to extract from"},
      "path": {"type": "string", "description": "Dot notation path (e.g., 'user.name', 'items.0.title')"},
      "default": {"description": "Default value if path not found"}
    },
    "required": ["source", "path"]
  },
  "output_schema": {
    "type": "object",
    "properties": {
      "value": {"description": "Extracted value from the path"},
      "found": {"type": "boolean", "description": "Whether the path was found in the source"}
    },
    "required": ["value", "found"]
  },
  "version": "1.0.0",
  "is_active": true,
  "created_at": "2026-03-01T12:00:00",
  "updated_at": "2026-03-01T12:00:00"
}
```

**Errors:** `404` if the system tool does not exist.

---

## User Tools

### List User Tools

```
GET /api/v1/tools
```

Returns user-configured tool instances with optional filters.

Returns all tool instances (single-user deployment).

```bash
curl "http://localhost/api/v1/tools?system_tool_id=data.extract&is_active=true"
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `system_tool_id` | string | No | Filter by parent system tool ID |
| `is_active` | bool | No | Filter by active flag |
| `page` | int | No | Page number (1-based) |
| `page_size` | int | No | Items per page |

**Response** `200 OK`

This endpoint returns a `PaginatedUserToolsResponse` envelope (`data` + `pagination`), unlike [List System Tools](#list-system-tools) which returns a bare array.

```json
{
  "data": [
    {
      "id": "ut_abc123",
      "name": "Author Name",
      "description": "Name of the first author",
      "system_tool_id": "data.extract",
      "configuration": {
        "path": "author.name",
        "default": "unknown"
      },
      "tags": ["metadata"],
      "is_active": true,
      "created_by": null,
      "created_at": "2026-03-05T10:00:00",
      "updated_at": "2026-03-05T10:00:00",
      "system_tool": null
    }
  ],
  "pagination": {
    "total": 1,
    "page": 1,
    "page_size": 50,
    "total_pages": 1,
    "has_next": false,
    "has_prev": false
  }
}
```

### Create User Tool

```
POST /api/v1/tools
```

Creates a new user tool as a configured instance of a system tool.

The local operator owns all tools (single-user deployment).

```bash
curl -X POST http://localhost/api/v1/tools \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Author Name",
    "description": "Name of the first author",
    "system_tool_id": "data.extract",
    "configuration": {
      "path": "author.name",
      "default": "unknown"
    },
    "tags": ["metadata"],
    "is_active": true
  }'
```

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `name` | string | Yes | -- | Tool name |
| `description` | string | No | `null` | Human-readable description |
| `system_tool_id` | string | Yes | -- | ID of the parent system tool |
| `configuration` | object | Yes | -- | Tool-specific configuration parameters |
| `tags` | string[] | No | `null` | Searchable tags |
| `is_active` | bool | No | `true` | Whether the tool is active |

**Response** `201 Created` -- returns the full `UserToolResponse` object (see List User Tools for shape).

### Get User Tool

```
GET /api/v1/tools/{tool_id}
```

Returns a single user tool by ID. `system_tool` is always `null`; read the parent tool with [Get System Tool](#get-system-tool).

```bash
curl http://localhost/api/v1/tools/ut_abc123
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `tool_id` | string (path) | Yes | User tool ID |

**Response** `200 OK` -- returns a single `UserToolResponse` (see List User Tools for shape).

**Errors:** `404` if the user tool does not exist.

### Update User Tool

```
PATCH /api/v1/tools/{tool_id}
```

Partial update -- only include the fields you want to change.

The local operator can update any tool (single-user deployment).

```bash
curl -X PATCH http://localhost/api/v1/tools/ut_abc123 \
  -H "Content-Type: application/json" \
  -d '{
    "description": "Updated description",
    "configuration": {
      "path": "authors.0.name",
      "default": "unknown"
    },
    "is_active": false
  }'
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | No | Tool name |
| `description` | string | No | Description |
| `configuration` | object | No | Configuration parameters (replaces existing) |
| `tags` | string[] | No | Tags (replaces existing) |
| `is_active` | bool | No | Active flag |

An explicit `null` is a `422` for `name`, `configuration` and `is_active`; leave a field out to keep its value. Other fields can be cleared with `null`.

**Response** `200 OK` -- returns the updated `UserToolResponse`.

**Errors:** `404` if the user tool does not exist.

### Delete User Tool

```
DELETE /api/v1/tools/{tool_id}
```

Permanently deletes a user tool.

The local operator can delete any tool (single-user deployment).

```bash
curl -X DELETE http://localhost/api/v1/tools/ut_abc123
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `tool_id` | string (path) | Yes | User tool ID |

**Response** `204 No Content` -- empty body on success.

**Errors:** `404` if the user tool does not exist.

---

## Tool Statistics

### Get Tool Stats

```
GET /api/v1/tools/stats/{tool_type}/{tool_id}
```

Returns execution statistics for a specific tool. No statistics are recorded today, so the answer is always `404`; the shape below is what the endpoint is defined to return.

```bash
curl http://localhost/api/v1/tools/stats/system/data.extract
```

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `tool_type` | string (path) | Yes | `system` or `user` |
| `tool_id` | string (path) | Yes | Tool ID |

**Response** `200 OK`

```json
{
  "tool_type": "system",
  "tool_id": "data.extract",
  "total_calls": 320,
  "successful_calls": 305,
  "failed_calls": 15,
  "avg_execution_ms": 8500,
  "last_called_at": "2026-03-09T08:30:00",
  "updated_at": "2026-03-09T08:30:13"
}
```

**Errors:** `404` if statistics are not found for the given tool type and ID.
