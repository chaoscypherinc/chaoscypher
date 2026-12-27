---
title: Backup API
description: REST API for creating, downloading, restoring, and managing Chaos Cypher database backups at /api/v1/backup.
---

# Backup API

Create, restore, and manage database backups.

**Base path:** `/api/v1/backup`

:::note[Authentication required]

All backup endpoints require an authenticated user when auth is enabled.

:::

---

## Create Backup

```
POST /api/v1/backup
```

Creates a backup of the current database. The schedule never deletes a backup made here; delete it yourself when you no longer need it. A database with no tables is refused: there is nothing in it to back up.

#### Response

**Status:** `201 Created`

```json
{
  "database": "default",
  "filename": "app_20260413_142530.db",
  "size": 5242880,
  "created_at": "20260413_142530",
  "scheduled": false
}
```

#### curl Example

```bash
curl -s -X POST http://localhost/api/v1/backup
```

---

## List Backups

```
GET /api/v1/backup
```

Lists all available backups for the current database.

#### Response

**Status:** `200 OK`

```json
{
  "backups": [
    {
      "database": "default",
      "filename": "app_20260413_142530.db",
      "size": 5242880,
      "created_at": "20260413_142530",
      "scheduled": true
    }
  ]
}
```

`scheduled` is `true` for a backup the schedule made, which it deletes again once there are enough newer ones.

#### curl Example

```bash
curl -s http://localhost/api/v1/backup
```

---

## Restore Backup

```
POST /api/v1/backup/{filename}/restore
```

Replaces a database with one of its backups, as one transaction: a restore that fails leaves the database as it was. The previous state is kept beside the database as `app.db.pre_restore_<UTC timestamp>`, or `app.db.unreadable_<UTC timestamp>` when the database could not be read; the newest three of each are kept.

#### Path Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `filename` | string | Yes | Backup filename (format: `app_YYYYMMDD_HHMMSS.db`) |

#### Query Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `database` | string | Yes | The database to replace. `409 Conflict` when it is not the active one |

#### Response

**Status:** `200 OK`

```json
{
  "database": "default",
  "restored_from": "app_20260413_142530.db",
  "safety_copy": "app.db.pre_restore_20260414_091512_003417"
}
```

#### curl Example

```bash
curl -s -X POST "http://localhost/api/v1/backup/app_20260413_142530.db/restore?database=default"
```

---

## Download Backup

```
GET /api/v1/backup/{filename}/download
```

Downloads a backup file as a binary SQLite database.

#### Path Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `filename` | string | Yes | Backup filename |

#### Query Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `database` | string | No | The database the backup belongs to. `409 Conflict` when it is not the active one |

#### Response

**Status:** `200 OK`
**Content-Type:** `application/x-sqlite3`

Binary file download.

#### curl Example

```bash
curl -s http://localhost/api/v1/backup/app_20260413_142530.db/download -o backup.db
```

---

## Delete Backup

```
DELETE /api/v1/backup/{filename}
```

Deletes a specific backup file.

#### Path Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `filename` | string | Yes | Backup filename |

#### Query Parameters

| Parameter | Type | Required | Description |
|-----------|------|----------|-------------|
| `database` | string | Yes | The database the backup belongs to. `409 Conflict` when it is not the active one |

#### Response

**Status:** `204 No Content`

No response body.

#### curl Example

```bash
curl -s -X DELETE "http://localhost/api/v1/backup/app_20260413_142530.db?database=default"
```

---

## Response Models Reference

### BackupResponse

| Field | Type | Description |
|-------|------|-------------|
| `database` | string | Database name |
| `filename` | string | Backup filename |
| `size` | integer | File size in bytes |
| `created_at` | string | Creation timestamp in UTC, formatted `YYYYMMDD_HHMMSS` (the backup filename stamp; no offset marker) |
| `scheduled` | boolean | Whether the schedule made it (and may delete it) |

### BackupListResponse

| Field | Type | Description |
|-------|------|-------------|
| `backups` | BackupSummaryResponse[] | List of available backups, each with the fields of BackupResponse |

### RestoreResponse

| Field | Type | Description |
|-------|------|-------------|
| `database` | string | Database name |
| `restored_from` | string | Backup filename that was restored |
| `safety_copy` | string or null | Filename of the copy of the previous state; null when there was no database |
