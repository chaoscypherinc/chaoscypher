# Chaos Cypher Interface - Web UI
# Multi-stage build for optimized production image

# uv only reads uv.lock during the build (see config/install-locked.sh).
FROM ghcr.io/astral-sh/uv:0.12.21@sha256:a7aed3216253ee804de3e2d8afa5073baa1a177335345d43845cd4165e43b711 AS uv

# Stage 1: Produce openapi.json from the FastAPI app so the frontend stage
# can generate TypeScript types without a host-side `make types` step.
FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS types-builder

# Silence pip's "running as root" warning. The container's filesystem is
# already the isolation boundary — a venv adds no real benefit here.
ENV PIP_ROOT_USER_ACTION=ignore

WORKDIR /build

# uv reads the lock, pip installs from it. Every workspace member's pyproject.toml is
# needed to read the lock, also those of packages this image does not contain.
COPY --from=uv /uv /usr/local/bin/uv
COPY packages/docker/config/install-locked.sh /usr/local/bin/install-locked.sh
COPY pyproject.toml uv.lock /build/
COPY packages/core/pyproject.toml   /build/packages/core/pyproject.toml
COPY packages/cortex/pyproject.toml /build/packages/cortex/pyproject.toml
COPY packages/neuron/pyproject.toml /build/packages/neuron/pyproject.toml
COPY packages/cli/pyproject.toml    /build/packages/cli/pyproject.toml

RUN --mount=type=cache,target=/root/.cache/pip \
    install-locked.sh /usr/local chaoscypher-core chaoscypher-cortex

COPY packages/core/src /build/packages/core/src
COPY packages/cortex/src /build/packages/cortex/src

RUN CHAOSCYPHER_SCHEMA_ONLY=1 \
    CHAOSCYPHER_DATA_DIR=/tmp/oa \
    LOG_LEVEL=WARNING \
    PYTHONPATH=/build/packages/core/src:/build/packages/cortex/src \
    python -c "import json; from chaoscypher_cortex.main import app; open('/build/openapi.json', 'w').write(json.dumps(app.openapi()))"

# Stage 2: Build
FROM node:22.24.0-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400 AS builder

WORKDIR /app

# Copy package files
COPY packages/interface/package*.json packages/interface/.npmrc ./

# Install dependencies
RUN npm ci

# Copy source code
COPY packages/interface ./

# The API types are generated, not committed
COPY --from=types-builder /build/openapi.json /app/openapi.json
RUN npx openapi-typescript /app/openapi.json -o src/types/generated/api.ts

# Build production bundle
RUN npm run build

# Stage 3: Production (non-root nginx)
FROM nginxinc/nginx-unprivileged:1.31.7-alpine@sha256:b5047b9b76845eac124358373c6852377c52e4b05834a47647e955dd91cb8f1e

# Copy built assets from builder
COPY --from=builder /app/dist /usr/share/nginx/html

# Copy nginx configuration. The main config is templated so Docker can inject
# CHAOSCYPHER_EDGE_AUTH_TOKEN into the protected API proxy rules.
#
# This image consumes static nginx configs; the all-in-one container renders
# equivalents from Pydantic settings via chaoscypher_core.services.orchestration,
# but the interface image doesn't ship the chaoscypher CLI so it keeps the
# static files (kept in sync by hand). A future PR may add a build-time render
# step to eliminate the duplication.
# The base image then reads the name servers for that file from /etc/resolv.conf.
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY packages/docker/config/multi-interface-nginx.conf /etc/nginx/templates/default.conf.template
COPY packages/docker/config/proxy-common.conf /etc/nginx/proxy-common.conf
COPY packages/docker/config/proxy-public.conf /etc/nginx/proxy-public.conf
COPY packages/docker/config/edge-auth-proxy.conf /etc/nginx/edge-auth-proxy.conf
COPY packages/docker/config/edge-unauthorized.conf /etc/nginx/edge-unauthorized.conf
COPY packages/docker/config/security-headers.conf /etc/nginx/security-headers.conf
COPY packages/docker/multi-container/interface/edge-auth-entrypoint.sh /edge-auth-entrypoint.sh
# The base image runs as uid 101, who may not write in / — not even during the build.
USER root
RUN sed -i 's/\r$//' /edge-auth-entrypoint.sh && chmod +x /edge-auth-entrypoint.sh
USER 101

# Expose port (nginx-unprivileged listens on 8080 by default)
EXPOSE 8080

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD wget --quiet --tries=1 --spider http://127.0.0.1:8080/ || exit 1

# Start nginx
ENTRYPOINT ["/edge-auth-entrypoint.sh"]
CMD ["nginx", "-g", "daemon off;"]
