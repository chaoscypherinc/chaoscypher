---
id: backup-restore
title: Backup and Restore
description: What chaoscypher backup captures, how to restore, and a worked retention example.
---

# Backup and Restore

Chaos Cypher stores all persistent state in a single SQLite database (`app.db`) per knowledge base. Backups are point-in-time copies of that file, written with SQLite's `VACUUM INTO` (the migration auto-backup uses SQLite's online backup API), so you can back up a live, actively-used database without stopping the container.

## What a backup captures

A backup captures the entire `app.db` file for a given database, which includes:

- **All graph data** — nodes, edges, templates, relationships.
- **All source metadata and extraction results** — source rows, chunk records, quality counters, stage-progress entries.
- **Automations** — workflow definitions, trigger rules, execution history.
- **Chat history** — all chat sessions and message threads for that database.

What a backup does **not** capture:

- **Configuration** — `settings.yaml` in the data dir (LLM provider, API keys, Lexicon login, embedding settings). Back it up separately; it contains secrets, so store the copy securely.
- **Login and API keys** — `<data_dir>/credentials.json` (operator password hash, hashed API keys) and `<data_dir>/secrets/` (session secret) live outside `app.db`; copy them alongside the backup or you will need to re-run `/setup` and re-mint API keys after a disaster restore.
- **Uploaded source files** — raw documents under `<data_dir>/databases/<db_name>/sources/<source_id>/`. Back these up separately if you need to re-run extraction without re-uploading. (The sibling `uploads/` directory is scratch space for in-flight uploads and is empty at rest — backing it up captures nothing.)
- **Valkey queue state** — in-flight tasks. Drain the queue (wait for the Queue Monitor to show zero pending tasks) before taking a backup you intend to restore from.
- **Vector index files** — the sqlite-vec virtual tables are embedded in `app.db`, so they are included. Cached embedding model weights under `<data_dir>/models/` are not; they are re-downloaded on demand.
- **Container logs** — `/data/logs/` is not part of the database backup.

## Creating a backup

### Via the REST API

The primary backup interface is the Cortex API. The endpoint creates a clean, compacted copy using `VACUUM INTO`, which compresses freed pages and avoids blocking active writers.

:::note Authentication
Every request must authenticate with either the browser session cookie or an API key. There is no HTTP Basic Auth. Mint an API key via **Settings → General → API Keys** in the web UI (which calls `POST /api/v1/auth/keys`); keys are prefixed `cc_live_`. Pass it as a Bearer token, e.g. `export CHAOSCYPHER_API_KEY=cc_live_...`. Note that `http://localhost` resolves through the nginx edge, which performs `auth_request` verification, so the same auth applies to every example on this page.
:::

```bash
# Create a backup of the current database
curl -s -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -X POST http://localhost/api/v1/backup \
  | jq .

# Example response
{
  "database": "default",
  "filename": "app_20260601_143022.db",
  "size": 12582912,
  "created_at": "20260601_143022",
  "scheduled": false
}
```

The backup file is written to:

```
<data_dir>/backups/<database_name>/app_YYYYMMDD_HHMMSS.db
```

For example, with `data_dir=/data` and database `default`:

```
/data/backups/default/app_20260601_143022.db
```

### Via the maintenance UI

Open **Settings → Backup** in the web interface. The Backups panel shows existing backups and a **Create Backup Now** button.

### Listing existing backups

```bash
curl -s -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  http://localhost/api/v1/backup \
  | jq .backups
```

### Downloading a backup

```bash
curl -s -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -OJ \
  "http://localhost/api/v1/backup/app_20260601_143022.db/download"
```

## Restoring a backup

### Via the REST API

```bash
curl -s -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -X POST \
  "http://localhost/api/v1/backup/app_20260601_143022.db/restore?database=default"
```

`database` names the database to replace. It must be the active one: if another database is active by now, the request is refused with `409 Conflict` and nothing changes. Backups of two databases can have the same filename, so the filename alone does not say which one you mean.

The restore endpoint:

1. Checks the backup file: a damaged one, or one with no tables, is refused.
2. Checks that the disk has room for the safety copy and the restored content.
3. Copies the current state to `app.db.pre_restore_<UTC timestamp>` beside the database. The response names it as `safety_copy`. The newest three of these copies are kept, so a second restore does not lose what the first one replaced; each is as large as the database. A database too damaged to read is copied as it is, to `app.db.unreadable_<UTC timestamp>`, and never takes the place of a readable copy. A restore that fails before it replaces anything removes its own copy again.
4. Replaces the database's content in one transaction. If anything stops it partway (a full disk, a crash), the database stays as it was. If something else keeps writing to the database, the restore gives up with an error and changes nothing.

Open connections, the worker's included, go on with the restored content. One restore runs at a time per database, and no backup of it is deleted meanwhile.

### Via the maintenance UI

Open **Settings → Backup**, find the backup in the list, and click **Restore**. The list shows the backups of the active database, and the dialog names the database it replaces. To restore another database, switch to it first.

### Manual restore (container stopped)

If the API is unreachable, restore manually. On the default install, `/data` is a named Docker volume — those paths do not exist on the host — so run the copy inside a helper container that mounts the volume (find the name with `docker volume ls | grep chaoscypher`):

```bash
# Stop the container
docker compose stop chaoscypher

# Replace the database and remove WAL files (adjust the volume name,
# database name, and backup filename to match your install)
docker run --rm -v chaoscypher_app-data:/data alpine sh -c '
  cp /data/backups/default/app_20260601_143022.db /data/databases/default/app.db &&
  rm -f /data/databases/default/app.db-wal /data/databases/default/app.db-shm'

# Restart
docker compose start chaoscypher
```

If you bind-mount `/data` from a host directory instead, the plain commands work directly on the host:

```bash
cp /data/backups/default/app_20260601_143022.db /data/databases/default/app.db
rm -f /data/databases/default/app.db-wal /data/databases/default/app.db-shm
```

Restore a database only under the name it had. Its rows carry that name, so in a hand copy under another name (`databases/default/` copied to `databases/copy/`) the sources are not found, and the worker's cleanup deletes the copy's uploaded files and page images (`sources/` and `images/`) as leftovers once they are a day old.

### After restoring

A backup made by an older version may be from before a schema upgrade. After you restore one through the app or the API, the database stays blocked, so nothing changes it behind your back. Start the older version to stay on it, or upgrade the restored database (a backup is taken first):

```bash
chaoscypher upgrade
```

After a [manual restore](#manual-restore-container-stopped) there is no such block: the next start applies the pending migrations.

## Migration pre-upgrade backups

Cortex automatically creates a backup before applying any pending Alembic migration to an existing database (building a new database's schema takes none: there is nothing to back up). These auto-backups land in the database's own folder (not the API backup directory):

```
<data_dir>/databases/<db_name>/backups/pre-<first-pending-revision>-<YYYYMMDDTHHMMSSZ>.db
```

For example, with `data_dir=/data` and database `default`:

```
/data/databases/default/backups/pre-0019-20260601T123045Z.db
```

To roll back a failed migration, use the `db migrate` command:

```bash
chaoscypher db migrate status    # see what's pending and where the auto-backup is
chaoscypher db migrate rollback  # restore from the pre-upgrade auto-backup
```

See [Upgrading](./upgrading.md) for the full upgrade and rollback procedure.

## Worked example: cron backup with retention

Scheduled backups are already on by default (daily, 7 retained — tune under **Settings → Backup → Scheduled Backups** or the `backup.*` keys in `settings.yaml`). The schedule counts from the newest scheduled backup on disk, so restarts do not reset it: a server that starts with none newer than one interval makes one right away. They cover **every database**, each on its own:

- **Schedule** — a database is backed up when its own newest scheduled backup is one interval old, so a new database gets its first backup at the next check.
- **Failure** — a backup that fails is logged as `scheduled_backup_failed` with the database's name and tried again at the next check (within the hour). The other databases are backed up as usual.
- **Space** — before each backup the disk must have room for that database plus 100 MB. With one large and one small database on a nearly full disk, the small one is still backed up.
- **Retention** — the count is per database: 7 retained and 3 databases is up to 21 files. Old backups are deleted only after a new one is complete, so a database whose backups fail keeps the ones it has, and so does one that has lost its tables (backing it up is refused). The backups of a deleted database are left for you to remove.
- **Your own backups** — the schedule counts and deletes only the backups it made itself. It marks each with an empty file beside it, `app_YYYYMMDD_HHMMSS.db.scheduled`. A backup you made (**Create Backup Now**, the API, a cron job) and any file with another name are never deleted. Backups from before Chaos Cypher marked its own cannot be told apart, so they count as yours: delete the ones you no longer need under **Settings → Backup**.

Reach for cron when you need scheduling or retention beyond what those settings offer. This cron job covers the active database: it runs daily at 02:00, creates a backup via the API, and deletes backups older than 14 days. The retention `find` runs inside the container (`docker exec`) because `/data` is a named Docker volume on the default install; if you bind-mount `/data` from the host, you can run `find /data/backups/default ...` directly instead.

```bash
# /etc/cron.d/chaoscypher-backup
# Store the API key in a root-only file (e.g. chmod 600 /etc/chaoscypher/api_key)
# rather than inlining it in the crontab.
0 2 * * * root \
  curl -s -H "Authorization: Bearer $(cat /etc/chaoscypher/api_key)" -X POST http://localhost/api/v1/backup > /dev/null && \
  docker exec chaoscypher find /data/backups/default -name "app_*.db" -mtime +14 -delete
```

You can also use the API's delete endpoint to prune old backups by filename:

```bash
# Delete a specific backup
curl -s -H "Authorization: Bearer $CHAOSCYPHER_API_KEY" \
  -X DELETE \
  "http://localhost/api/v1/backup/app_20260515_020000.db?database=default"
```

## Backup storage location

By default, backups are written under `<data_dir>/backups/`. If you mount `/data` as a Docker named volume or bind-mount, backups persist across container recreations. Copy the backup directory to off-site storage (object storage, another host) for disaster recovery:

```bash
# On a named-volume install, first copy the backups out of the container:
docker cp chaoscypher:/data/backups ./chaoscypher-backups

# Then ship them off-site (or rsync /data/backups/ directly on bind-mount installs):
rsync -az ./chaoscypher-backups/ user@backup-host:/backups/chaoscypher/
```

### Backups made before the data folder was followed

Until December 2026, backups always read and wrote under `/data`, also when the data folder was another one.
If yours is not `/data` and there is a `/data/backups/` folder, its files are copies of the databases under
`/data/databases/`, which may not be the ones you use now. They are therefore not listed. To use one, check
that it is the right database, then copy it to `<data_dir>/backups/<database_name>/`: it is then in the list
and can be restored like any other.

## Full disaster recovery

A database backup alone is not enough to rebuild a working install on a fresh host — the configuration and credential files live outside `app.db`. For complete recovery, copy these alongside your backups:

- **`<data_dir>/settings.yaml`** — all engine configuration: LLM provider choice, API keys, embedding settings. Contains secrets, so store the copy securely.
- **`<data_dir>/credentials.json`** — the operator password hash and hashed API keys. Without it you must re-run `/setup` and re-mint API keys.
- **`<data_dir>/secrets/`** — the session secret and other auto-generated tokens.
- **`<data_dir>/databases/<db_name>/sources/`** — the raw uploaded source files, one directory per source ID (optional; only needed to re-run extraction without re-uploading). This is the directory to copy — **not** the sibling `uploads/`, which holds only transient `.upload` temp files that each request deletes on the way out.

The simplest approach is to periodically snapshot the entire `/data` volume in addition to the API-driven database backups.

## See also

- [Production Deployment](./production.md) — TLS, scaling, log rotation
- [Upgrading](./upgrading.md) — pre-upgrade backup procedure and schema rollback
