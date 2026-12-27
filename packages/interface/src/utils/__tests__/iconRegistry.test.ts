// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';
import { PICKER_CURATED_ICONS } from '../iconRegistry';
import { getIconDataUri } from '../iconSprites';
import { findMuiIcon } from '../icons';

// The packs as they ship, read from Core.
const PACKS = import.meta.glob<string>(
  '../../../../core/src/chaoscypher_core/services/sources/engine/extraction/domains/plugins/*.jsonld',
  { query: '?raw', import: 'default', eager: true },
);

/** Every `icon` value anywhere in a pack. */
function iconsIn(value: unknown): string[] {
  if (Array.isArray(value)) return value.flatMap(iconsIn);
  if (value === null || typeof value !== 'object') return [];
  return Object.entries(value).flatMap(([key, inner]) =>
    /(^|:)icon$/.test(key) && typeof inner === 'string' ? [inner] : iconsIn(inner),
  );
}

const shipped = [...new Set(Object.values(PACKS).flatMap((text) => iconsIn(JSON.parse(text))))].sort();

// An icon that is missing does not fail: it is drawn as the default one.
describe('the icons the shipped packs name', () => {
  it('are read from the packs', () => {
    expect(Object.keys(PACKS).length).toBeGreaterThan(10);
    expect(shipped.length).toBeGreaterThan(100);
  });

  it('are all in the registry', () => {
    expect(shipped.filter((name) => !findMuiIcon(name))).toEqual([]);
  });

  it('can all be drawn on the graph canvas', () => {
    expect(shipped.filter((name) => !getIconDataUri(name))).toEqual([]);
  });
});

it('every icon the picker offers is in the registry', () => {
  const offered = Object.values(PICKER_CURATED_ICONS).flat();
  expect(offered.filter((name) => !findMuiIcon(name))).toEqual([]);
});
