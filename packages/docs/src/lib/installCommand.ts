// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The one `docker run` the homepage quotes, in its two forms.
 *
 * The hero's one-liner and the Get Started card's complete command used to be
 * typed apart, and the one-liner lost `--add-host` (the 2026-10-29 docs audit):
 * a Linux Docker Engine user who copied it could not reach Ollama on the host,
 * because the image points at `host.docker.internal`. Both forms are built from
 * the same pieces here, so a flag added to one reaches the other.
 * `test_public_docs_guards.py` checks that every public `docker run` of the
 * image, this file included, carries the host-gateway flag.
 */
export const IMAGE = "ghcr.io/chaoscypherinc/chaoscypher";
export const DATA_VOLUME = "-v chaoscypher-data:/data";
/** Tells the setup that `-p` below opens the port to this computer only. */
export const PUBLISHED_ON = "-e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1";
export const HOST_GATEWAY = "--add-host=host.docker.internal:host-gateway";

/** HTTP only, unnamed container: the quickest try. */
export const QUICK_RUN_CMD = `docker run -d -p 127.0.0.1:80:80 ${PUBLISHED_ON} \\\n${DATA_VOLUME} ${HOST_GATEWAY} \\\n${IMAGE}`;

/** Named container, HTTPS-ready: the command the install docs give. */
export const FULL_RUN_CMD = [
  "docker run -d --name chaoscypher \\",
  "  -p 127.0.0.1:80:80 \\",
  "  -p 127.0.0.1:443:443 \\",
  `  ${PUBLISHED_ON} \\`,
  `  ${DATA_VOLUME} \\`,
  `  ${HOST_GATEWAY} \\`,
  `  ${IMAGE}:latest`,
].join("\n");
