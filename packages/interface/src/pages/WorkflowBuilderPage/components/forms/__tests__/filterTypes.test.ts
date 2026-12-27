// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';
import { emptyFilter, filtersToJson, jsonToFilters, neverMatches } from '../filterTypes';

describe('trigger filters', () => {
  it('leave every saved value as it was when nothing is edited', () => {
    const saved = {
      entity_type: 'node',
      count: 5,
      flag: true,
      nothing: null,
      digits: '5',
      old: { operator: 'contains', value: 'x' },
    };

    expect(filtersToJson(jsonToFilters(saved))).toEqual(saved);
  });

  it('keep the kind of value when one is edited', () => {
    const [count, digits] = jsonToFilters({ count: 5, digits: '5' });

    expect(
      filtersToJson([
        { ...count, text: '6' },
        { ...digits, text: '6' },
      ]),
    ).toEqual({ count: 6, digits: '6' });
  });

  it('store a new filter as text and skip one without a field', () => {
    expect(
      filtersToJson([{ ...emptyFilter(), field: 'entity_type', text: 'edge' }, emptyFilter()]),
    ).toEqual({ entity_type: 'edge' });
  });

  it('say which saved filter can never match', () => {
    const [plain, old] = jsonToFilters({ a: 'x', b: { operator: 'contains', value: 'x' } });

    expect([neverMatches(plain), neverMatches(old)]).toEqual([false, true]);
    expect(neverMatches({ ...old, text: 'x' })).toBe(false);
  });
});
