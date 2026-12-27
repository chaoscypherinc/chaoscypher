// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

// A setup file of the tests. Every browser has ReadableStream and jsdom does not, and a VM context
// lacks what only Node brings. Beside vitest.config.ts because src/ knows no Node module.
import { ReadableStream } from 'node:stream/web';

Object.assign(globalThis, { ReadableStream });
