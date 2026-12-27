---
title: Lexicon Hub API
description: REST API for the Lexicon Hub package registry — OAuth 2.0 device auth, package search, publish, and download endpoints at /api/v1/lexicon.
---

# Lexicon Hub

Package registry for sharing and discovering Chaos Cypher knowledge packages. Supports device authorization (OAuth 2.0 RFC 8628), username/password login, and direct token authentication for CI/automation.

**Base path:** `/api/v1/lexicon`

---

## Authentication

A successful login is stored in `settings.yaml` and used by later requests. No endpoint returns the token. It is sent only to the Hub that issued it; everybody who uses this installation, with any API key, acts on the Hub as that user. A `lexicon_url` other than the Hub in the settings (`lexicon.url`) is refused with `400`. So is a Hub on the internet with a plain `http://` address (`LEXICON_PLAIN_HTTP`). When an environment variable sets a token, that one stays in use after a login, and the answer says so in `note`. See [Credential Storage](../../lexicon-hub/authentication.md#credential-storage).

### Initiate Device Authorization

```
POST /api/v1/lexicon/auth/device
```

Starts an OAuth 2.0 Device Authorization Grant flow (RFC 8628). Returns a user code and verification URL for the user to complete authentication in a browser.

#### Request Body

| Field         | Type   | Required | Default          | Description                |
|---------------|--------|----------|------------------|----------------------------|
| `lexicon_url` | string | No       | The Hub in the settings (`lexicon.url`) | Lexicon server URL |
| `client_id`   | string | No       | `chaoscypher`    | OAuth client identifier    |
| `scope`       | string | No       | `read write`     | Requested OAuth scopes     |

#### Example

```bash
curl -X POST "http://localhost/api/v1/lexicon/auth/device" \
  -H "Content-Type: application/json" \
  -d '{
    "lexicon_url": "https://lexicon.chaoscypher.com",
    "client_id": "chaoscypher",
    "scope": "read write"
  }'
```

#### Response

`200 OK`

```json
{
  "device_code": "d1b2c3d4-e5f6-7890-abcd-ef1234567890",
  "user_code": "ABCD-1234",
  "verification_uri": "https://lexicon.chaoscypher.com/device",
  "verification_uri_complete": "https://lexicon.chaoscypher.com/device?code=ABCD-1234",
  "expires_in": 900,
  "interval": 5
}
```

##### LexiconDeviceCodeResponse

| Field                        | Type        | Description                              |
|------------------------------|-------------|------------------------------------------|
| `device_code`                | string      | Code for polling the token endpoint      |
| `user_code`                  | string      | Code the user enters at the verification URL |
| `verification_uri`           | string      | URL where the user completes auth        |
| `verification_uri_complete`  | string/null | URL with the user code pre-filled        |
| `expires_in`                 | int         | Seconds until the codes expire (default: 900) |
| `interval`                   | int         | Minimum polling interval in seconds (default: 5) |

---

### Poll for Device Token

```
POST /api/v1/lexicon/auth/poll
```

Single non-blocking poll to check whether the user has completed browser authentication. Returns immediately with a success or pending status.

#### Request Body

| Field         | Type   | Required | Default          | Description                     |
|---------------|--------|----------|------------------|---------------------------------|
| `device_code` | string | Yes      | --               | Device code from the initial request |
| `lexicon_url` | string | No       | The Hub in the settings (`lexicon.url`) | Lexicon server URL |
| `client_id`   | string | No       | `chaoscypher`    | OAuth client identifier         |

#### Example

```bash
curl -X POST "http://localhost/api/v1/lexicon/auth/poll" \
  -H "Content-Type: application/json" \
  -d '{
    "device_code": "d1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "lexicon_url": "https://lexicon.chaoscypher.com",
    "client_id": "chaoscypher"
  }'
```

#### Response -- Pending

`200 OK`

```json
{
  "success": false,
  "username": null,
  "lexicon_url": "https://lexicon.chaoscypher.com",
  "message": "Authorization pending - user has not completed auth"
}
```

#### Response -- Success

`200 OK`

```json
{
  "success": true,
  "username": "johndoe",
  "lexicon_url": "https://lexicon.chaoscypher.com",
  "message": "Successfully authenticated"
}
```

#### Error Responses

| Status | Condition                     |
|--------|-------------------------------|
| `403`  | Access denied by user         |
| `408`  | Device code expired           |

---

### Login with Username and Password

```
POST /api/v1/lexicon/auth/login
```

Authenticates with the Lexicon using username and password credentials.

#### Request Body

| Field         | Type   | Required | Default          | Description           |
|---------------|--------|----------|------------------|-----------------------|
| `username`    | string | Yes      | --               | Lexicon username      |
| `password`    | string | Yes      | --               | Lexicon password      |
| `lexicon_url` | string | No       | The Hub in the settings (`lexicon.url`) | Lexicon server URL |

#### Example

```bash
curl -X POST "http://localhost/api/v1/lexicon/auth/login" \
  -H "Content-Type: application/json" \
  -d '{
    "username": "johndoe",
    "password": "s3cret"
  }'
```

#### Response

`200 OK`

```json
{
  "success": true,
  "username": "johndoe",
  "lexicon_url": "https://lexicon.chaoscypher.com",
  "message": "Successfully logged in"
}
```

##### LexiconAuthResponse

| Field         | Type        | Description                             |
|---------------|-------------|-----------------------------------------|
| `success`     | bool        | Whether the operation succeeded         |
| `username`    | string/null | Authenticated username (if applicable)  |
| `lexicon_url` | string      | Lexicon URL used for the operation      |
| `message`     | string      | Human-readable status message           |
| `note`        | string/null | What else to know: an environment variable's token stays in use |

#### Error Responses

| Status | Condition              |
|--------|------------------------|
| `401`  | Invalid credentials    |
| `503`  | Lexicon server unavailable |

---

### Set Token Directly

```
POST /api/v1/lexicon/auth/token
```

Sets a JWT access token directly, bypassing interactive login. Designed for CI/CD pipelines and automation.

#### Request Body

| Field         | Type        | Required | Default          | Description                         |
|---------------|-------------|----------|------------------|-------------------------------------|
| `token`       | string      | Yes      | --               | JWT access token                    |
| `username`    | string/null | No       | `null`           | Optional username (for display)     |
| `lexicon_url` | string      | No       | The Hub in the settings (`lexicon.url`) | Lexicon server URL |

#### Example

```bash
curl -X POST "http://localhost/api/v1/lexicon/auth/token" \
  -H "Content-Type: application/json" \
  -d '{
    "token": "eyJhbGciOiJIUzI1NiIs...",
    "username": "ci-bot"
  }'
```

#### Response

`200 OK`

```json
{
  "success": true,
  "username": "ci-bot",
  "lexicon_url": "https://lexicon.chaoscypher.com",
  "message": "Token saved successfully"
}
```

---

### Logout

```
POST /api/v1/lexicon/auth/logout
```

Removes the stored login; the Hub is not told. If an environment variable of the server still sets a token, `success` is `false` and `message` says so.

#### Example

```bash
curl -X POST "http://localhost/api/v1/lexicon/auth/logout"
```

#### Response

`200 OK`

```json
{
  "success": true,
  "username": null,
  "lexicon_url": "https://lexicon.chaoscypher.com",
  "message": "Successfully logged out"
}
```

---

### Get Auth Status

```
GET /api/v1/lexicon/auth/status
```

Returns the current authentication status without making any external requests.

#### Example

```bash
curl "http://localhost/api/v1/lexicon/auth/status"
```

#### Response -- Authenticated

`200 OK`

```json
{
  "authenticated": true,
  "username": "johndoe",
  "lexicon_url": "https://lexicon.chaoscypher.com",
  "token_present": true
}
```

#### Response -- Not Authenticated

`200 OK`

```json
{
  "authenticated": false,
  "username": null,
  "lexicon_url": "https://lexicon.chaoscypher.com",
  "token_present": false
}
```

##### LexiconAuthStatus

| Field           | Type        | Description                          |
|-----------------|-------------|--------------------------------------|
| `authenticated` | bool        | Whether a login is stored that has not expired or been refused |
| `username`      | string/null | Username of the login (if any)       |
| `lexicon_url`   | string/null | Configured Lexicon URL               |
| `token_present` | bool        | Whether a token is stored. `true` with `authenticated: false` means: log in again |
| `note`          | string/null | Why the login is not sent to the Hub, if it is not (plain `http://` over the internet) |

---

## Packages

### Search Packages

```
GET /api/v1/lexicon/search
```

Search for packages on the Lexicon registry. An empty query returns all packages.

#### Query Parameters

| Parameter      | Type        | Required | Default     | Description                                                        |
|----------------|-------------|----------|-------------|--------------------------------------------------------------------|
| `query`        | string      | No       | `""`        | Search query string (empty returns all)                            |
| `page`         | int         | No       | `1`         | Page number (1-indexed, minimum: 1)                                |
| `limit`        | int/null    | No       | server default (50) | Results per page (minimum: 1, maximum: 100 — higher values are clamped to 100) |
| `sort_by`      | string      | No       | `downloads` | Sort field: `relevance`, `stars`, `downloads`, `newest`, `updated`, `name` |
| `is_public`    | bool/null   | No       | `null`      | Filter by visibility (`true` or `false`)                           |
| `owner_id`     | string/null | No       | `null`      | Filter by owner ID                                                 |
| `conformance_class` | string/null | No       | `null`      | Filter by CCX conformance class (e.g. `ccx-core`) |

#### Examples

```bash
# Search all packages
curl "http://localhost/api/v1/lexicon/search"

# Search by keyword
curl "http://localhost/api/v1/lexicon/search?query=medical"

# Search with filters
curl "http://localhost/api/v1/lexicon/search?query=finance&sort_by=stars&is_public=true&conformance_class=ccx-core"

# Paginated results
curl "http://localhost/api/v1/lexicon/search?query=science&page=2&limit=10"
```

#### Response

`200 OK`

```json
{
  "packages": [
    {
      "id": "repo-abc123",
      "name": "medical-ontology",
      "description": "Comprehensive medical knowledge graph with ICD-10 mappings",
      "owner_username": "johndoe",
      "owner_name": "John Doe",
      "owner_id": "user-xyz789",
      "is_public": true,
      "conformance_classes": ["ccx-core"],
      "is_signed": false,
      "star_count": 42,
      "version_count": 3,
      "download_count": 1250,
      "created_at": 1704067200000,
      "updated_at": 1709251200000
    }
  ],
  "total": 1,
  "page": 1,
  "limit": 50
}
```

##### LexiconSearchResponse

| Field      | Type                   | Description                      |
|------------|------------------------|----------------------------------|
| `packages` | `LexiconPackageInfo[]` | Array of matching packages       |
| `total`    | int                    | Total number of matches          |
| `page`     | int                    | Current page number              |
| `limit`    | int                    | Results per page                 |

##### LexiconPackageInfo

| Field            | Type   | Description                                                                      |
|------------------|--------|----------------------------------------------------------------------------------|
| `id`             | string | Unique repository ID                                                             |
| `name`           | string | Repository/package name                                                          |
| `description`    | string | Package description                                                              |
| `owner_username` | string | Owner's username                                                                 |
| `owner_name`     | string | Owner's display name                                                             |
| `owner_id`       | string | Owner's user ID                                                                  |
| `is_public`      | bool   | Public visibility                                                                |
| `conformance_classes` | list[string]/null | CCX conformance classes the package satisfies (e.g. `["ccx-core"]`) |
| `is_signed`      | bool/null | Whether the package is cryptographically signed                       |
| `star_count`     | int    | Number of stars                                                                  |
| `version_count`  | int    | Number of published versions                                                     |
| `download_count` | int    | Total downloads across all versions                                              |
| `created_at`     | int    | Creation timestamp (Unix milliseconds)                                           |
| `updated_at`     | int    | Last update timestamp (Unix milliseconds)                                        |

---

### Get Package Info

```
GET /api/v1/lexicon/r/{owner}/{name}
```

Retrieve metadata for a specific package by owner and name.

#### Path Parameters

| Parameter | Type   | Required | Description              |
|-----------|--------|----------|--------------------------|
| `owner`   | string | Yes      | Package owner's username |
| `name`    | string | Yes      | Repository/package name  |

#### Example

```bash
curl "http://localhost/api/v1/lexicon/r/johndoe/medical-ontology"
```

#### Response

`200 OK`

```json
{
  "id": "repo-abc123",
  "name": "medical-ontology",
  "description": "Comprehensive medical knowledge graph with ICD-10 mappings",
  "owner_username": "johndoe",
  "owner_name": "John Doe",
  "owner_id": "user-xyz789",
  "is_public": true,
  "conformance_classes": ["ccx-core"],
  "is_signed": false,
  "star_count": 42,
  "version_count": 3,
  "download_count": 1250,
  "created_at": 1704067200000,
  "updated_at": 1709251200000
}
```

#### Error Responses

| Status | Condition         |
|--------|-------------------|
| `404`  | Package not found |

---

### Import Package

```
POST /api/v1/lexicon/import
```

Queue a Lexicon package import from the registry into the current Chaos Cypher database. The operation runs asynchronously in the background — poll the returned `task_id` via [`GET /api/v1/queue/tasks/{task_id}`](queue.md#get-task) to track progress.

#### Request Body

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `owner_username` | string | Yes | -- | Lexicon package owner username |
| `repo_name` | string | Yes | -- | Lexicon package repository name |
| `version` | string | No | `"latest"` | Package version tag |

```json
{
  "owner_username": "acme",
  "repo_name": "research-graph",
  "version": "latest"
}
```

#### Response

**Status:** `202 Accepted`

```json
{
  "message": "Import of acme/research-graph queued. Check Queue Monitor for status.",
  "task_id": "task-abc123def456",
  "status": "queued",
  "owner_username": "acme",
  "repo_name": "research-graph",
  "version": "latest"
}
```

| Field | Type | Description |
|-------|------|-------------|
| `message` | string | Human-readable status message |
| `task_id` | string | Queue task ID to poll for progress |
| `status` | string | Initial task status (`"queued"`) |
| `owner_username` | string | Package owner |
| `repo_name` | string | Package repository name |
| `version` | string | Package version being imported |

#### curl Example

```bash
curl -X POST http://localhost/api/v1/lexicon/import \
  -H "Content-Type: application/json" \
  -d '{
    "owner_username": "acme",
    "repo_name": "research-graph",
    "version": "latest"
  }'
```

#### Errors

| Status | Description |
|--------|-------------|
| `503`  | Queue service unavailable |

---

### Upload Package

```
POST /api/v1/lexicon/upload
```

Upload a package archive (`.ccx`) to the Lexicon registry. Requires authentication.

#### Request

Multipart form upload with query parameters for metadata.

#### Query Parameters

| Parameter | Type        | Required | Default | Description                         |
|-----------|-------------|----------|---------|-------------------------------------|
| `public`  | bool        | No       | `true`  | Make package publicly visible       |
| `message` | string/null | No       | `null`  | Optional upload/commit message      |

#### File Field

| Field  | Type       | Required | Description                        |
|--------|------------|----------|------------------------------------|
| `file` | UploadFile | Yes      | Package archive file (`.ccx`)      |

#### Example

```bash
curl -X POST "http://localhost/api/v1/lexicon/upload?public=true&message=Initial+release" \
  -H "Authorization: Bearer eyJhbGciOiJIUzI1NiIs..." \
  -F "file=@my-package.ccx"
```

#### Response

`202 Accepted` — the upload is processed asynchronously, so the response is
the queued job envelope (job id + status), not the finished package metadata:

```json
{
  "job_id": "job_1a2b3c",
  "status": "queued",
  "message": "Upload queued for processing"
}
```

#### Error Responses

| Status | Condition                     |
|--------|-------------------------------|
| `409`  | `LEXICON_SIGN_IN_NEEDED`: not logged in to the Hub, or the login has expired or was refused |
| `403`  | Insufficient permissions      |
| `413`  | Package file exceeds `batching.max_upload_bytes` (default 5 GB) — error code `PAYLOAD_TOO_LARGE` |
| `503`  | Lexicon server unavailable    |

---

## Error Handling

All Lexicon endpoints return errors in the unified envelope used across the API (see [Error Format](index.md#error-format)):

```json
{
  "error": "LEXICON_UPSTREAM_ERROR",
  "message": "Upstream lexicon request failed",
  "details": null
}
```

### Status Code Mapping

Errors from the upstream Lexicon server are mapped to HTTP status codes:

| Upstream Status | API Status | Meaning              |
|-----------------|------------|----------------------|
| `401` (login endpoints) | `401` | Wrong username or password |
| `401` (other endpoints) | `409` | `LEXICON_SIGN_IN_NEEDED`: log in to the Hub (again). Not `401`, which here means your Chaos Cypher session |
| `403`           | `403`      | Forbidden            |
| `404`           | `404`      | Not found            |
| `408`           | `408`      | Request timeout      |
| `410`           | `408`      | Gone (code expired)  |
| `429`           | `429`      | Upstream rate limit (passed through so it is not mistaken for an outage) |
| Other           | `503`      | Service unavailable  |
