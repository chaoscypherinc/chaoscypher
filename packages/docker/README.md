# Chaos Cypher Docker

Docker deployment for the Chaos Cypher knowledge graph platform.

## Quick Start (All-in-One)

The recommended way to run Chaos Cypher — a single container with all services bundled.

```bash
make docker-up
```

Or directly:

```bash
cd packages/docker
docker compose up
```

Open [http://localhost](http://localhost) when the container is healthy.

### What's inside

A single container running Nginx, Valkey, Cortex (API), and Neuron (workers) via supervisord.

| Port | Service |
|------|---------|
| 80 | HTTP (Nginx → Cortex API + static frontend) |
| 443 | HTTPS (optional, add certs to `/data/secrets/tls/`) |

### Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `HOST_PORT_HTTP` | `80` | Host port for HTTP |
| `HOST_PORT_HTTPS` | `443` | Host port for HTTPS |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `MEM_LIMIT` | `4g` | Container memory limit. Default is sized for 8 GB Docker Desktop hosts; raise to `8g`–`16g` for heavy ingest workloads. |
| `CHAOSCYPHER_BIND` | `0.0.0.0` | Address the ports are published on; `.env.example` sets `127.0.0.1` |
| `CHAOSCYPHER_SETUP_CODE` | (made at the first start) | A setup code of your own, 10 characters or more |
| `CHAOSCYPHER_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1` | Names the app answers to (Host header) |
| `CHAOSCYPHER_EDGE_AUTH_TOKEN_FILE` | managed by Docker entrypoints | Internal nginx-to-Cortex trust token path; normally leave unset |

### Optional media dependencies (OCR / audio / video ingest)

The default image omits `tesseract`, `ffmpeg`, and language packs — saving roughly 400 MB. These are only needed for the OCR, audio transcription, and video ingest paths. To enable them, build with:

```bash
docker build --build-arg INCLUDE_MEDIA=1 -f packages/docker/Dockerfile -t chaoscypher/chaoscypher:full .
```

Or via compose:

```bash
INCLUDE_MEDIA=1 docker compose build
```

The `INCLUDE_MEDIA` build-arg defaults to `0` (lean image). Set it to `1` to get a `chaoscypher:full`-equivalent image with all media processing tools included.

### TLS

Place `server.crt` and `server.key` in `/data/secrets/tls/` (inside the data volume). The entrypoint detects them automatically and switches to HTTPS mode with HTTP→HTTPS redirect.

### Who can reach it

Copy `.env.example` to `.env` for a new installation: its `CHAOSCYPHER_BIND=127.0.0.1` publishes the ports for this computer only. Without a `.env` the ports are open to your network (`0.0.0.0`), as they always were.

For other computers on your home network, set `CHAOSCYPHER_BIND=0.0.0.0` and tick *Let other computers on my home network reach this installation* in the setup. Creating the account then needs the setup code, which `docker compose logs` shows. Compose passes `CHAOSCYPHER_BIND` on as `CHAOSCYPHER_PUBLISHED_ON`, so that the app knows it.

### Generated edge-auth token

Chaos Cypher generates the internal edge-auth token automatically. Operators do not need to set `CHAOSCYPHER_EDGE_AUTH_TOKEN`. Nginx adds the token after it verifies the user session, and Cortex only trusts `X-Auth-User` when the matching token is present.

The token is generated once per deployment data volume and reused across normal container restarts:

| Deployment | Token location |
|------------|----------------|
| All-in-one | `/data/secrets/edge_auth_token` |
| Multi-container production | `edge-auth-data` Docker volume mounted at `/run/chaoscypher-edge/.edge_auth_token` |

To rotate the token, stop the stack, remove the token file or `edge-auth-data` volume, and start the stack again. The next startup creates a fresh token and shares it with nginx and Cortex.

### Rebuild

```bash
make docker-rebuild
```

## Multi-Container (Development)

For contributors who need hot-reload and per-service logs. Runs Cortex, Neuron, Interface, and Valkey as separate containers.

The dev stack requires a Valkey queue password — `docker compose` aborts with `QUEUE_PASSWORD must be set for dev environment` if it is missing (the all-in-one container generates one; the multi-container stacks do not):

```bash
export QUEUE_PASSWORD="$(openssl rand -base64 32)"
make docker-dev
```

Or directly:

```bash
cd packages/docker/multi-container
docker compose -f docker-compose.dev.yml up
```

| Service | URL | Description |
|---------|-----|-------------|
| Interface | http://localhost:3000 | Vite dev server with HMR |
| Cortex API | http://localhost:8080 | FastAPI with watchdog auto-restart |
| Valkey | Internal only | Queue backend |

### Production (multi-container)

```bash
make docker-prod
```

Multi-container production auto-generates the edge-auth token in the `edge-auth-data` Docker volume. As with the dev stack, operators must provide a Valkey queue password:

```bash
export QUEUE_PASSWORD="$(openssl rand -base64 32)"
make docker-prod
```

#### Your own compose file

The services find each other as `valkey.chaoscypher.internal` and `cortex.chaoscypher.internal`. A bare name such as `valkey` goes to your network's name server while that container is down, and whatever answers there gets the queue password and the jobs. The web image asks for `cortex.chaoscypher.internal`, so it needs the alias. If you wrote your own compose file, add these lines, with your own network names:

```yaml
services:
  valkey:
    networks:
      backend:
        aliases: [valkey.chaoscypher.internal]
  cortex:
    environment:
      - QUEUE_HOST=valkey.chaoscypher.internal.  # with the dot at the end
    networks:
      frontend:
        aliases: [cortex.chaoscypher.internal]
      backend:
  neuron:
    environment:
      - QUEUE_HOST=valkey.chaoscypher.internal.
  interface:
    dns: [127.0.0.1]
    dns_opt: ["ndots:1"]  # only here: never on a service that needs names from outside
```

Without `QUEUE_HOST`, Cortex and the worker look for Valkey at `127.0.0.1`. A file that only adds to ours needs nothing: the bare names still work.

In the development stack, a `CHAOSCYPHER_ALLOWED_HOSTS` of your own must name `cortex.chaoscypher.internal`: the Vite server asks Cortex by that name.

### Stop all services

```bash
make docker-down
```

## Directory Structure

```
packages/docker/
├── Dockerfile              # All-in-one image (default)
├── docker-compose.yml      # All-in-one compose (default)
├── .env.example            # Environment template
│
├── config/                 # All-in-one supporting configs
│   ├── edge-auth-proxy.conf # Protected proxy auth_request headers
│   ├── edge-unauthorized.conf # Auth failure handling
│   ├── proxy-public.conf   # Public proxy header stripping
│   ├── proxy-common.conf   # Shared proxy headers (multi-container interface only)
│   ├── multi-interface-nginx.conf # Static nginx template for multi-container interface
│   ├── entrypoint.sh       # Shared startup script (invokes renderer)
│   ├── run-logged.sh       # Runs one service: passes the stop signal on, keeps its log
│   ├── log-prefix.sh       # Log line prefixer
│   └── install-locked.sh   # Installs exactly what uv.lock names, in every Python image
│
# nginx-http.conf, nginx-https.conf, supervisord.conf, and valkey-args.txt are
# rendered at container start by `python -m chaoscypher_core.services.orchestration`
# from Pydantic settings (templates live in
# packages/core/src/chaoscypher_core/services/orchestration/templates/). The
# multi-container interface image consumes proxy-common.conf and
# multi-interface-nginx.conf as static files because it doesn't ship the
# chaoscypher CLI.
│
├── multi-container/        # Multi-service deployment
│   ├── docker-compose.dev.yml
│   ├── docker-compose.prod.yml
│   ├── cortex/             # API server
│   │   ├── Dockerfile
│   │   ├── Dockerfile.dev
│   │   └── healthcheck.py
│   ├── neuron/             # Background workers
│   │   ├── Dockerfile
│   │   ├── Dockerfile.dev
│   │   └── healthcheck.py
│   └── interface/          # Web UI (nginx template: config/multi-interface-nginx.conf)
│       ├── Dockerfile
│       ├── Dockerfile.dev
│       └── edge-auth-entrypoint.sh
│
└── test/                   # Testing infrastructure
    ├── Dockerfile
    └── docker-compose.yml
```

## Data Persistence

All data is stored in a Docker volume mounted at `/data`:

```
/data/
├── databases/          # SQLite databases (includes all search indices in app.db)
│   └── default/
│       ├── app.db
│       ├── sources/    # Uploaded files, one folder per source
│       └── images/     # Page images made from them
├── mcp/                # MCP tool upload sandbox (prompt-injection boundary)
├── sources/            # Only from versions up to 0.8.0: a copy of each source's text,
│                       # deleted with its source
├── models/             # Cached embedding models
├── plugins/            # Operator-supplied Python plugins
├── logs/               # Application logs
├── backups/            # Database backups
├── queue/              # Valkey persistence (AOF + RDB snapshots)
├── credentials.json    # Local-auth password hash + API keys (operator-managed via UI)
├── settings.yaml       # User configuration
├── workers.yaml        # Worker overrides (optional)
└── secrets/            # Deployment secrets (root-managed)
    ├── queue_password         # Auto-generated Valkey password
    ├── session_secret         # Auto-generated session HMAC key
    ├── edge_auth_token        # Auto-generated nginx-to-Cortex trust token
    ├── supervisor_password    # Auto-generated supervisord password (root-only)
    └── tls/                   # TLS certificates (optional, operator-supplied)
        ├── server.crt
        └── server.key
```

Ephemeral runtime state (nginx active-config symlink, Valkey ACL, edge-auth nginx
snippet, rendered `valkey-args.txt`) lives under `/run/chaoscypher/` and is
regenerated on every container boot — never persisted.

## Troubleshooting

### View logs

```bash
# All-in-one
docker logs -f chaoscypher

# Multi-container
cd packages/docker/multi-container
docker compose -f docker-compose.dev.yml logs -f cortex
```

### Rebuild images

```bash
# All-in-one
make docker-rebuild

# Multi-container
cd packages/docker/multi-container
docker compose -f docker-compose.dev.yml build --no-cache
```

### Port conflicts

Change the host port via environment variable:

```bash
HOST_PORT_HTTP=8080 make docker-up
```

### Valkey "memory overcommit must be enabled" warning

If Valkey logs `WARNING Memory overcommit must be enabled!`, the host kernel's `vm.overcommit_memory` is at its default. Valkey can still run, but background saves may fail under low-memory conditions. Fix once on the host (requires root):

```bash
# One-shot (until next reboot):
sudo sysctl vm.overcommit_memory=1

# Persist across reboots:
echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-valkey.conf
sudo sysctl --system
```

This is a host setting — it cannot be changed from inside the container without `--privileged`, which we intentionally avoid.
