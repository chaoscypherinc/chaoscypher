# Chaos Cypher Neuron - Background task workers
FROM ghcr.io/astral-sh/uv:0.12.21@sha256:a7aed3216253ee804de3e2d8afa5073baa1a177335345d43845cd4165e43b711 AS uv

FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS wheels-builder

ENV PIP_ROOT_USER_ACTION=ignore \
    PIP_DISABLE_PIP_VERSION_CHECK=1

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
    pip install --upgrade pip build

RUN --mount=type=cache,target=/root/.cache/pip \
    install-locked.sh /install chaoscypher-core chaoscypher-neuron

COPY packages/core/README.md   /build/packages/core/README.md
COPY packages/core/src         /build/packages/core/src
COPY packages/neuron/README.md /build/packages/neuron/README.md
COPY packages/neuron/src       /build/packages/neuron/src

RUN --mount=type=cache,target=/root/.cache/pip \
    python -m build --wheel --outdir /wheels /build/packages/core && \
    python -m build --wheel --outdir /wheels /build/packages/neuron

# Neuron depends on Core only (no Cortex, no Runtime; see CLAUDE.md).
# --no-deps: everything they need came from the lock above.
RUN pip install --prefix=/install --ignore-installed --no-deps /wheels/*.whl

FROM python:3.14.10-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

WORKDIR /app

# Install system dependencies for media processing (OCR + audio extraction)
RUN apt-get update && \
    apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng ffmpeg && \
    rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# Copy prebuilt wheels and dependencies into the runtime image. No editable
# installs or workspace source are needed at runtime.
COPY --from=wheels-builder /install /usr/local/

# Copy healthcheck script
COPY packages/docker/multi-container/neuron/healthcheck.py /healthcheck.py

# Copy shared entrypoint script (strip CRLF for Windows git checkout compatibility)
COPY packages/docker/config/entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

# Create non-root user and data directory with correct ownership.
# Docker named volumes initialize from the container filesystem on first use,
# so /data will be owned by appuser when the volume is created.
RUN groupadd -g 1000 appuser && \
    useradd -u 1000 -g appuser -s /bin/bash -m appuser && \
    mkdir -p /data && \
    chown appuser:appuser /data

# Health check matches docker-compose.prod.yml `neuron.healthcheck` so bare
# `docker run` deploys can detect a dead worker without compose-level health.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "/healthcheck.py"]

USER appuser

ENTRYPOINT ["/entrypoint.sh"]

# Default: Start unified worker (can be overridden)
CMD ["cc-neuron"]
