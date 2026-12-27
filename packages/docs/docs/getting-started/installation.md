---
id: installation
title: Installation
description: Install Chaos Cypher via Docker — all-in-one container or multi-container dev stack. Includes prerequisites, LLM provider setup, and first-run verification steps.
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';

# Installation

## Prerequisites

| Requirement | Version | Purpose |
|-------------|---------|---------|
| Docker | Latest | Container orchestration |
| Make | Any | Build commands (optional) |
| uv | 0.11+ | Python dependency management (contributors only — end users only need Docker) |

You also need an LLM provider. [Ollama](https://ollama.com/) is recommended for fully local operation.

Install uv via the [official installer](https://docs.astral.sh/uv/getting-started/installation/) — `curl -LsSf https://astral.sh/uv/install.sh | sh` on macOS/Linux, or the equivalent PowerShell command on Windows.

## Docker All-in-One (Recommended)

The fastest way to get Chaos Cypher running. A single container with all services bundled.

### Run the published image (recommended)

The launch install path is the all-in-one image published to the GitHub
Container Registry:

```bash
docker run -d --name chaoscypher --stop-timeout 60 \
  -p 127.0.0.1:80:80 \
  -p 127.0.0.1:443:443 \
  -e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1 \
  -v chaoscypher-data:/data \
  --add-host=host.docker.internal:host-gateway \
  ghcr.io/chaoscypherinc/chaoscypher:latest
```

The setup wizard opens at [http://localhost](http://localhost). Only this computer can reach the
installation; [Who can reach it](#who-can-reach-it) says how to open it to your home network.

Port `443` is published so HTTPS keeps working if you later enable TLS under
**Settings → General → TLS / HTTPS**; until then only `80` is served.

Prefer Compose? Save this as `docker-compose.yml` and run `docker compose up -d`:

```yaml
name: chaoscypher
services:
  chaoscypher:
    image: ghcr.io/chaoscypherinc/chaoscypher:latest
    container_name: chaoscypher
    ports:
      - "127.0.0.1:80:80"
      - "127.0.0.1:443:443"
    environment:
      # Tells the setup where the ports above are published
      - CHAOSCYPHER_PUBLISHED_ON=127.0.0.1
    volumes:
      - chaoscypher-data:/data
    extra_hosts:
      # Lets the container reach an Ollama running on the host (Linux engines
      # don't resolve host.docker.internal without this)
      - "host.docker.internal:host-gateway"
    restart: unless-stopped
volumes:
  chaoscypher-data:
```

:::note[Image publication]

The image is built and pushed by the
[`publish-ghcr.yml`](https://github.com/chaoscypherinc/chaoscypher/blob/main/.github/workflows/publish-ghcr.yml)
workflow on every tagged GitHub Release (`vX.Y.Z`). Each release publishes
the semver tags plus `latest`.

:::

### Who can reach it

Two things decide, and other computers get in only if both say yes:

1. **The published port.** `-p 127.0.0.1:80:80` is reachable from this computer only, `-p 80:80` from your whole network.
2. **The answer in the setup**, *Let other computers on my home network reach this installation*. It is not
   ticked by default. You can change it later under **Settings → General → Network access**.

If this computer has a public internet address, as a rented server does, "other computers" includes the internet.

`CHAOSCYPHER_PUBLISHED_ON` tells the setup where the port is published, because a container cannot see that itself.
Give it the address from `-p`. It opens nothing.

For **other computers too**, start the container without `127.0.0.1:` and without the `-e` line:

```bash
docker run -d --name chaoscypher --stop-timeout 60 \
  -p 80:80 \
  -p 443:443 \
  -v chaoscypher-data:/data \
  --add-host=host.docker.internal:host-gateway \
  ghcr.io/chaoscypherinc/chaoscypher:latest
```

The setup now asks for a **setup code** before it creates the account, so that nobody on your network can be faster than
you. The code is in the container's log:

```bash
docker logs chaoscypher
```

Tick the box in the setup. Then open `http://<address of this computer>` on the other computer and sign in.

If the container runs already, remove it (`docker rm -f chaoscypher`) and start it with the other command. Your data is
in the volume and stays.

To reach it from outside your home, use a VPN such as WireGuard or Tailscale on your own devices.

### Podman

Rootless Podman needs other ports and three more flags than Docker:

```bash
podman run -d --name chaoscypher --stop-timeout 60 \
  -p 127.0.0.1:8080:80 \
  -p 127.0.0.1:8443:443 \
  -e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1 \
  -v chaoscypher-data:/data \
  --sysctl net.ipv4.ip_unprivileged_port_start=0 \
  --network pasta:--map-guest-addr,10.0.2.3 \
  --add-host=host.docker.internal:10.0.2.3 \
  ghcr.io/chaoscypherinc/chaoscypher:latest
```

Open [http://localhost:8080](http://localhost:8080). For other computers too, leave out `127.0.0.1:` twice and the `-e` line, as
above; the setup code is in `podman logs chaoscypher`. On this computer, open `http://127.0.0.1:8080` then: Podman also
opens the port for `localhost` over IPv6, and nothing answers there.

- `--sysctl` lets the web server in the container use port 80, as Docker does by itself.
- `--network` and `--add-host` are for an Ollama server on the same computer. Podman gives the computer the
  address `169.254.1.2` in the container, which is in the range of the cloud metadata services. Chaos Cypher
  never connects to that range, so the Ollama server shows as offline. The two flags give the computer another
  address; take one that your network does not use. The computer's own LAN address does not work from inside the
  container.
- Ollama must listen on more than loopback (`OLLAMA_HOST=0.0.0.0`).

For an Ollama server on another computer you need neither `--network` nor `--add-host`: set its address under
**Settings → Models**.

### Build from source (alternative / development)

No published image required — clone the repository and build the all-in-one
image locally:

```bash
git clone https://github.com/chaoscypherinc/chaoscypher.git
cd chaoscypher
make docker-up
```

Without a `.env` file, Compose publishes the ports to your whole network and the setup asks for the setup code (`docker
compose logs`). For this computer only, first copy the example: `cp packages/docker/.env.example packages/docker/.env`.

`make docker-up` builds the all-in-one image from `packages/docker/Dockerfile`
and starts it via `docker compose`.

This starts everything at [http://localhost](http://localhost):

| Port | Service |
|------|---------|
| 80 | Web UI + REST API (via Nginx) |
| 443 | HTTPS (optional, requires TLS certs) |

### Startup

While services initialize, the browser shows a **startup page** with live component health indicators. Once all services are ready, the page automatically redirects to the application.

If you encounter an error, custom error pages provide contextual messages and a link to report issues on GitHub with pre-filled diagnostic information.

### Verify

Open [http://localhost](http://localhost) in your browser. You should see the startup page briefly, then the Chaos Cypher interface.

Check the API is responding:

```bash
curl http://localhost/api/v1/health
```

## Multi-Container (Development)

For contributors working from a clone of the repository who need hot-reload and per-service logs. Requires Python 3.14+ and Node.js 24+.

```bash
cd chaoscypher
make install
export QUEUE_PASSWORD="$(openssl rand -base64 32)"
make docker-dev
```

:::note[QUEUE_PASSWORD is required]

The dev stack hard-requires the `QUEUE_PASSWORD` environment variable — `docker compose` aborts with `QUEUE_PASSWORD must be set for dev environment` if it is missing. The all-in-one container auto-generates this password on first boot; the dev stack does not, so export one (as above) before `make docker-dev`.

:::

`make install` handles:

- Installing Python packages for all backend packages (core, cortex, neuron, cli)
- Installing Node.js dependencies for the interface
- Setting up pre-commit hooks
- Building the Docker test image

This starts separate containers:

| Service | URL | Description |
|---------|-----|-------------|
| Interface | [http://localhost:3000](http://localhost:3000) | Web UI (Vite HMR) |
| Cortex API | [http://localhost:8080/api/v1](http://localhost:8080/api/v1) | REST API (auto-restart) |
| Queue Monitor | [http://localhost:3000/queues](http://localhost:3000/queues) | Job queue dashboard |
| Valkey | Internal only | Queue backend |

## Local Development (without Docker services)

Start services individually after `make install`:

<Tabs>
<TabItem value="backend-api" label="Backend API">


```bash
cc-cortex start
```

</TabItem>
<TabItem value="workers" label="Workers">


```bash
cc-neuron
```

</TabItem>
<TabItem value="frontend" label="Frontend">


```bash
cd packages/interface
npm run dev
```

</TabItem>
</Tabs>


:::note[Valkey required]

The worker (Neuron) requires Valkey. Start it separately. Cortex and the worker look for it on this computer (`127.0.0.1`); set `QUEUE_HOST` if it runs elsewhere:
```bash
docker run -d -p 127.0.0.1:6379:6379 valkey/valkey:8.1.6-alpine
```

:::

## CLI Only

If you only need the command-line interface:

```bash
pip install chaoscypher-cli
```

Verify:

```bash
chaoscypher --help
```

## LLM Provider Setup

Chaos Cypher needs an LLM provider for chat and entity extraction, and an embedding model for search. The setup wizard of the web app and `chaoscypher setup` configure both; this section says what each provider needs.

<Tabs>
<TabItem value="ollama-local" label="Ollama (Local)">


Install [Ollama](https://ollama.com/). It is the default provider and needs no key.

Which models to pull depends on your GPU memory: the setup wizard asks for it and chooses a chat, an extraction and a vision model, and an Ollama embedding model. The web wizard can download them for you. The [preset table](../reference/cli/setup.md#vram-presets-ollama) lists them all; for a 16 GB card:

```bash
ollama pull qwen3.5:9b               # chat
ollama pull gemma4:12b               # extraction
ollama pull qwen3-vl:8b              # images and scanned pages
ollama pull qwen3-embedding:4b       # search
```

:::note[Linux: reaching host Ollama from Docker]

Docker deployments point the seeded Ollama instance at `http://host.docker.internal:11434`, which resolves on Docker Desktop (macOS/Windows) but **not** on native Linux Docker Engine. On Linux, either map the hostname to the host gateway:

```bash
docker run ... --add-host=host.docker.internal:host-gateway ...
```

(Compose equivalent: `extra_hosts: ["host.docker.internal:host-gateway"]` on the service.) Or edit the Ollama instance URL under **Settings → Models** to your host's IP (e.g. `http://172.17.0.1:11434`) and make sure Ollama listens beyond loopback (`OLLAMA_HOST=0.0.0.0`).

:::

:::warning[The models are the longest part of setup]

[Ollama's library](https://ollama.com/library) lists the four models for a 16 GB card at 6.6, 7.6, 6.2 and 2.5 GB, about 23 GB together. The web app adds documents and answers in chat only once every chat, extraction and vision model you chose is there; until then a banner names what is missing.

To start sooner, choose smaller models in the wizard or under **Settings → Models**, or set the vision model to **None (Disabled)**.

:::

</TabItem>
<TabItem value="openai" label="OpenAI">


Set your API key in [`settings.yaml`](configuration.md) or the web UI Settings page:

```yaml
llm:
  chat_provider: openai
  openai_api_key: sk-...
```

</TabItem>
<TabItem value="anthropic" label="Anthropic">


```yaml
llm:
  chat_provider: anthropic
  anthropic_api_key: sk-ant-...
```

</TabItem>
<TabItem value="gemini" label="Gemini">


```yaml
llm:
  chat_provider: gemini
  gemini_api_key: ...
```

</TabItem>
</Tabs>


:::note[Embeddings]

Search uses an embedding model of its own, which need not come from the LLM provider. With Ollama for chat the wizard proposes an Ollama embedding model. Without any choice, embeddings are made locally on the CPU with sentence-transformers: no key and no Ollama, only a one-time model download. You can choose either in the wizard's **Embeddings** step.

:::

## Next Steps

[Quick Start walkthrough](quickstart.md)

## Troubleshooting

### Port already in use

If port 80 is taken, change the host port in your environment:

```bash
HOST_PORT_HTTP=8080 make docker-up
```

### Volume permissions

The container runs as `appuser` (uid 1000). If you see permission errors on mounted volumes, ensure the host directory is writable by uid 1000.

### Switching between deployment modes

When switching between all-in-one and multi-container modes, stop all services first to avoid port conflicts:

```bash
make docker-down
```

:::warning Security defaults

By default, Cortex binds to `0.0.0.0`. Read the [self-hosted threat model](../security/self-hosted-threat-model.md) before exposing the service beyond loopback.

:::
