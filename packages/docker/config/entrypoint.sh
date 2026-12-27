#!/bin/bash
# Chaos Cypher Docker Entrypoint
# Ensures /data directory structure exists and is writable before starting the app.
# Works in both all-in-one and multi-container deployments.
#
# The Dockerfiles create a non-root 'appuser' (uid 1000) and /data owned by that user.
# Docker named volumes initialize ownership from the container filesystem on first use,
# so /data will be correctly owned when the volume is created.

set -e

DATA_DIR="/data"

# The all-in-one image is the one with nginx (and supervisord, and valkey). Only there
# does this script start as root and prepare /run and /etc. The multi-container images
# run it as appuser, who may write under /data and nowhere else.
ALL_IN_ONE=""
[ -f /etc/nginx/nginx.conf ] && ALL_IN_ONE=1

is_root() { [ "$(id -u)" = "0" ]; }

# Verify /data is writable (catches misconfigured volumes or stale permissions)
if ! touch "${DATA_DIR}/.write_test" 2>/dev/null; then
    echo ""
    echo "ERROR: ${DATA_DIR} is not writable by uid=$(id -u)."
    echo ""
    echo "This usually means the Docker volume has stale root ownership."
    echo "Fix by removing and recreating the volume:"
    echo ""
    echo "  docker compose down"
    echo "  docker volume rm chaoscypher_app-data"
    echo "  docker compose up --build"
    echo ""
    exit 1
fi
rm -f "${DATA_DIR}/.write_test"

# Create required subdirectories
mkdir -p "${DATA_DIR}/databases"
mkdir -p "${DATA_DIR}/logs"
mkdir -p "${DATA_DIR}/mcp"
mkdir -p "${DATA_DIR}/queue"
if is_root; then
    chown -R appuser:appuser "${DATA_DIR}/logs" "${DATA_DIR}/mcp" "${DATA_DIR}/queue"
fi

# Ephemeral runtime state (nginx active config, Valkey ACL, edge-auth snippet).
# Lives under /run so it never persists across container recreation.
# appuser:appuser 0700: nginx-ready and valkey-startup both rewrite files in
# here as appuser; root (the entrypoint) bypasses DAC for its own writes.
RUNTIME_DIR="/run/chaoscypher"
if [ -n "$ALL_IN_ONE" ]; then
    if is_root; then
        install -d -o appuser -g appuser -m 0700 "$RUNTIME_DIR"
    else
        mkdir -p "$RUNTIME_DIR"
    fi
fi

# ============================================================================
# Auto-generate deployment secrets on first run
# ============================================================================
# Single secrets tree at /data/secrets/. Files are root-owned with appuser
# read access (0640); supervisor_password is the sole root-only exception
# (0600) because a compromised appuser process must not be able to read it.
SECRETS_DIR="${DATA_DIR}/secrets"
TLS_DIR="${SECRETS_DIR}/tls"
if is_root; then
    install -d -o root -g appuser -m 0750 "$SECRETS_DIR"
    # tls/ is group-writable (0770) so cortex (appuser) can write
    # server.{crt,key} from the in-app "generate self-signed" flow.
    # nginx (also appuser) reads the same files. Operators dropping in
    # their own cert via `docker cp` need to chown root:appuser after.
    install -d -o root -g appuser -m 0770 "$TLS_DIR"
else
    (umask 027 && mkdir -p "$SECRETS_DIR" "$TLS_DIR")
fi

QUEUE_PW_FILE="${SECRETS_DIR}/queue_password"
SESSION_SECRET_FILE="${SECRETS_DIR}/session_secret"
EDGE_AUTH_TOKEN_FILE="${CHAOSCYPHER_EDGE_AUTH_TOKEN_FILE:-${SECRETS_DIR}/edge_auth_token}"
SUPER_PW_FILE="${SECRETS_DIR}/supervisor_password"

# create_secret FILE OWNER MODE LABEL — write stdin to FILE unless it exists.
# cortex and neuron share /data and can start at the same moment, so the file appears
# whole and once: written aside, then renamed without replacing the other one's.
create_secret() {
    local file="$1" owner="$2" mode="$3" label="$4" stage
    [ -f "$file" ] && return 0
    stage="$(mktemp "${file}.XXXXXX")"
    cat > "$stage"
    is_root && chown "$owner" "$stage"
    chmod "$mode" "$stage"
    mv -n "$stage" "$file" || true
    rm -f "$stage"
    [ -f "$file" ] || { echo "ERROR: could not create ${file}" >&2; exit 1; }
    echo "  ${label} generated at ${file}"
}
random_password() { head -c 64 /dev/urandom | base64 | tr -dc 'a-zA-Z0-9' | head -c 24; }

# Queue password (appuser-readable)
create_secret "$QUEUE_PW_FILE" root:appuser 640 "Queue password" < <(random_password)

# Session HMAC secret (appuser-readable; never regenerated — would invalidate cookies)
create_secret "$SESSION_SECRET_FILE" root:appuser 640 "Session HMAC secret" < <(head -c 32 /dev/urandom)

# Edge auth token (appuser-readable nginx-to-Cortex trust marker)
if [ -z "$CHAOSCYPHER_EDGE_AUTH_TOKEN" ]; then
    create_secret "$EDGE_AUTH_TOKEN_FILE" root:appuser 640 "Edge auth token" \
        < <(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
    export CHAOSCYPHER_EDGE_AUTH_TOKEN="$(cat "$EDGE_AUTH_TOKEN_FILE")"
fi

# Supervisor password (root-only — appuser cannot read or rewrite). Only the
# all-in-one image has a supervisord.
if [ -n "$ALL_IN_ONE" ]; then
    create_secret "$SUPER_PW_FILE" root:root 600 "Supervisor password" < <(random_password)
fi

# Export password env vars from files (unchanged contract for supervisord/cortex/neuron)
[ -z "$QUEUE_PASSWORD" ] && [ -f "$QUEUE_PW_FILE" ] && export QUEUE_PASSWORD="$(cat "$QUEUE_PW_FILE")"
[ -n "$ALL_IN_ONE" ] && [ -z "$SUPERVISOR_PASSWORD" ] && export SUPERVISOR_PASSWORD="$(cat "$SUPER_PW_FILE")"

if [ -n "$ALL_IN_ONE" ]; then
    # Stage + same-directory mv. RUNTIME_DIR is appuser-writable and this still
    # runs as root, so a shell `>` at the fixed path would follow a planted
    # symlink and overwrite whatever it points at (O_TRUNC). mktemp is
    # O_CREAT|O_EXCL, so a pre-planted link cannot be followed, and rename(2)
    # replaces the destination entry instead of following it.
    EDGE_TOKEN_STAGE="$(mktemp "${RUNTIME_DIR}/.edge-auth-token.XXXXXX")"
    printf 'set $chaoscypher_edge_auth_token "%s";\n' "$CHAOSCYPHER_EDGE_AUTH_TOKEN" > "$EDGE_TOKEN_STAGE"
    chmod 644 "$EDGE_TOKEN_STAGE"
    mv -f "$EDGE_TOKEN_STAGE" "${RUNTIME_DIR}/edge-auth-token-var.conf"
fi

# ============================================================================
# Render orchestration configs from Pydantic settings (single source of truth)
# ============================================================================
# Replaces hand-edited static nginx/supervisord/valkey configs with output of
# chaoscypher_core.services.orchestration.render_all. Configs always reflect
# current Pydantic settings — no drift possible.
#
# We invoke the renderer via ``python -m chaoscypher_core.services.orchestration``
# so the container's boot path depends on the runtime substrate (``core``)
# rather than on the user-facing ``chaoscypher-cli`` package. Only the all-in-one
# image has anything that reads these files, and there a missing core is fatal:
# nginx, valkey and supervisord would all be left without a config.
if [ -n "$ALL_IN_ONE" ]; then
    if ! python -c "import chaoscypher_core.services.orchestration" >/dev/null 2>&1; then
        echo "[entrypoint] FATAL: chaoscypher_core.services.orchestration is not importable" >&2
        echo "[entrypoint] but nginx is present (all-in-one mode). nginx-http.conf and" >&2
        echo "[entrypoint] valkey-args.txt cannot be rendered; container would boot into" >&2
        echo "[entrypoint] a broken state. Refusing to continue." >&2
        exit 1
    fi
    echo "[entrypoint] Rendering orchestration configs from Pydantic settings..."
    mkdir -p /etc/nginx/conf.d /etc/supervisor/conf.d

    CC_RENDER_DIR=$(mktemp -d)
    python -m chaoscypher_core.services.orchestration --output-dir "$CC_RENDER_DIR"

    # Move into place; route each file to its consumer.
    # The all-in-one container's nginx loads the active config via the
    # /etc/nginx/conf.d/default.conf -> /run/chaoscypher/nginx-active.conf
    # symlink switched in the all-in-one section below; nginx-active.conf in turn
    # symlinks to one of /etc/nginx/nginx-http.conf or /etc/nginx/nginx-https.conf.
    # These two files MUST live at /etc/nginx/ (not /etc/nginx/conf.d/) — Debian
    # nginx auto-includes conf.d/*.conf inside http {}, which would cause
    # duplicate log_format/limit_req_zone declarations and refuse to start.
    # proxy-common.conf must also live at /etc/nginx/ to match the
    # `include /etc/nginx/proxy-common.conf;` statements inside the rendered
    # nginx-http.conf and nginx-https.conf.
    mv "$CC_RENDER_DIR/nginx-http.conf"   /etc/nginx/nginx-http.conf
    mv "$CC_RENDER_DIR/nginx-https.conf"  /etc/nginx/nginx-https.conf
    mv "$CC_RENDER_DIR/proxy-common.conf" /etc/nginx/proxy-common.conf
    # The path the Dockerfile CMD starts supervisord with.
    mv "$CC_RENDER_DIR/supervisord.conf"  /etc/supervisor/conf.d/supervisord.conf
    mv "$CC_RENDER_DIR/valkey-args.txt"   "${RUNTIME_DIR}/valkey-args.txt"
    # Read by /healthcheck.py.
    mv "$CC_RENDER_DIR/cortex-port.txt"   "${RUNTIME_DIR}/cortex-port.txt"

    # multi-interface-nginx.conf is for the multi-container interface deployment;
    # the all-in-one container does not consume it. Drop it.
    rm -f "$CC_RENDER_DIR/multi-interface-nginx.conf"
    rmdir "$CC_RENDER_DIR"

    echo "[entrypoint] Orchestration configs rendered to /etc/nginx/, /run/chaoscypher/, /etc/supervisor/conf.d/"
fi

# ============================================================================
# All-in-one mode: service configuration
# ============================================================================
# Only runs when Nginx is present (all-in-one container).
# Multi-container deployments skip this section entirely.
#
# Log levels are decoupled:
#   LOG_LEVEL           → cortex + neuron (application, hot-reloadable via UI)
#   NGINX_LOGLEVEL      → nginx error log level (default: warn)
#   NGINX_ACCESS_LOG    → nginx access log on/off (default: off)
#   VALKEY_LOGLEVEL     → valkey log level (default: warning)
#   (Rate limiting moved to RateLimitSettings.enabled in settings.yaml)
#   SUPERVISOR_LOGLEVEL → supervisord log level (default: warn)
# ============================================================================

if [ -n "$ALL_IN_ONE" ]; then
    # Application log level (cortex + neuron only)
    export LOG_LEVEL="${LOG_LEVEL:-INFO}"
    export USE_JSON_LOGGING="${USE_JSON_LOGGING:-false}"

    # Infrastructure log levels — independent of LOG_LEVEL, production-quiet defaults
    export NGINX_LOGLEVEL="${NGINX_LOGLEVEL:-warn}"
    export NGINX_ACCESS_LOG="${NGINX_ACCESS_LOG:-off}"
    export VALKEY_LOGLEVEL="${VALKEY_LOGLEVEL:-warning}"
    export SUPERVISOR_LOGLEVEL="${SUPERVISOR_LOGLEVEL:-warn}"

    # Validate NGINX_LOGLEVEL to prevent config corruption
    case "$NGINX_LOGLEVEL" in
        debug|info|notice|warn|error|crit|alert|emerg) ;;
        *) NGINX_LOGLEVEL="warn" ;;
    esac

    # Configure Nginx error log level
    sed -i "s|error_log.*|error_log /dev/stderr ${NGINX_LOGLEVEL};|" /etc/nginx/nginx.conf

    # Configure Nginx access log
    if [ "$NGINX_ACCESS_LOG" = "off" ]; then
        sed -i 's|^\([[:space:]]\+\)access_log.*|\1access_log off;|' /etc/nginx/nginx.conf
    fi

    # Start with the static startup page config (no proxy_pass, no upstream errors).
    # nginx-ready switches nginx-active.conf → full proxy config once Cortex is listening.
    # conf.d/default.conf is a static root-owned include; only the runtime symlink
    # /run/chaoscypher/nginx-active.conf is appuser-writable.
    ln -sf /etc/nginx/nginx-startup.conf "${RUNTIME_DIR}/nginx-active.conf"

    # Rate limiting is now controlled by RateLimitSettings.enabled in
    # settings.yaml — the orchestration renderer emits limit_req_zone /
    # limit_req directives only when enabled. The previous sed-based
    # NGINX_RATE_LIMITING env-var toggle has been removed.
fi

# Drop root and exec the main command (supervisord) as appuser.
# All privileged setup above has already completed; PID 1 has no need
# for root. gosu performs an exec-style replacement so supervisord
# inherits PID 1 directly. Multi-container variants drop privileges
# via their Dockerfile `USER appuser` and do not need this branch.
#
# When the entrypoint is invoked by something that is already running
# as appuser (e.g. a manual `docker exec`), skip the gosu drop —
# gosu refuses to run from a non-root context.
if is_root; then
    # FIFO-based stdio bridge for the gosu privilege drop.
    #
    # Problem: after ``exec gosu appuser supervisord``, supervisord (now
    # appuser) cannot open ``/dev/stdout``. Docker connects PID 1's stdio
    # to a root-owned pipe; the pipe FD is inherited fine but the OPEN
    # syscall via the /dev/stdout symlink hits EACCES on the underlying
    # device. chmod on the symlink target is a no-op (Docker pipes don't
    # honor mode bits across UID boundaries). This affects both
    # supervisord's own logfile and every [program:*]'s stdout_logfile.
    #
    # Fix: create a world-writable FIFO that appuser can open, and start
    # a root-owned ``cat`` reader before the gosu drop. The reader
    # inherits root's connection to Docker's stdout, so anything written
    # to the FIFO from any UID flows through to ``docker logs``. The
    # template wires both supervisord.logfile and every program's
    # stdout_logfile to this FIFO path.
    STDOUT_FIFO=/run/chaoscypher/stdout.fifo
    rm -f "$STDOUT_FIFO" 2>/dev/null || true
    mkfifo -m 0666 "$STDOUT_FIFO"
    # cat reads from the FIFO forever; the trailing ``&`` keeps it
    # running in the background. Without ``</dev/null`` it would inherit
    # the entrypoint's stdin and could exit early on EOF; with it cat's
    # stdin is closed so it only blocks on the FIFO.
    cat "$STDOUT_FIFO" </dev/null &
    exec gosu appuser "$@"
else
    exec "$@"
fi
