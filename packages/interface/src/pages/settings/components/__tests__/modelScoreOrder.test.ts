// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';

import { partialRank } from '../modelScoreOrder';

describe('partialRank', () => {
  const rows = [
    { id: 'part', score: 98, chunks: { total: 20 }, isolated: { total: 65 } },
    { id: 'whole', score: 80, chunks: { total: 39 }, isolated: { total: 65 } },
    { id: 'low', score: 20, chunks: { total: 39 }, isolated: null },
  ];

  it('puts a row that ran part of a suite after the whole rows, whatever its score', () => {
    const partial = partialRank(rows, (r) => [r.chunks, r.isolated]);
    const order = [...rows].sort((a, b) => partial(a) - partial(b) || b.score - a.score);
    expect(order.map((r) => r.id)).toEqual(['whole', 'low', 'part']);
  });

  it('does not count a suite with no total, such as a chat run that hit the time limit', () => {
    const partial = partialRank([{ chat: { total: 79 } }, { chat: { total: null } }], (r) => [r.chat]);
    expect(partial({ chat: { total: null } })).toBe(0);
  });
});
