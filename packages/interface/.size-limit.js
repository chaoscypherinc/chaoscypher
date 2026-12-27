// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { readFileSync } from 'node:fs';
import { URL } from 'node:url';

// Every script a visitor downloads before the first page draws: the entry and all it imports
// statically. Vite names them in the built page (one <script>, one modulepreload each). A glob
// of the entry alone measured the first load or not, depending on how the bundler split it.
const page = readFileSync(new URL('./dist/index.html', import.meta.url), 'utf8');
const scripts = (tag) =>
  [...page.matchAll(new RegExp(`<${tag}[^>]*"/(assets/[^"]+\\.js)"`, 'g'))].map((m) => `dist/${m[1]}`);
const entry = scripts('script');
const imported = scripts('link rel="modulepreload"');
if (entry.length !== 1 || imported.length === 0) {
  throw new Error('dist/index.html no longer names one entry script and its preloads');
}

export default [
  {
    name: 'First load (entry + its static imports)',
    path: [...entry, ...imported],
    limit: '248 KB',
    brotli: true,
  },
  {
    name: 'Vendor chunk (MUI icons)',
    path: 'dist/assets/mui-icons-*.js',
    limit: '60 KB',
    brotli: true,
  },
  {
    name: 'Total bundle (all JS chunks)',
    path: 'dist/assets/*.js',
    limit: '705 KB',
    brotli: true,
  },
];
