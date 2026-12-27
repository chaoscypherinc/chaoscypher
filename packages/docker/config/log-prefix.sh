#!/bin/bash
# Prefix each line of stdin with a label for uniform log identification.
# Tees to a per-service log file so logs persist on disk while supervisor
# forwards stdout to docker logs.
#
# Usage: some-command 2>&1 | log-prefix [label]
# Services do not pipe into this themselves: run-logged does it (and says why).

LABEL="${1:-unknown}"
LOG_DIR="${LOG_PREFIX_DIR:-/data/logs}"

exec sed -u "s/^/[${LABEL}] /" | tee -a "${LOG_DIR}/${LABEL}.log"
