// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it, vi } from 'vitest';
import { editsBetween, saveEdits } from '../edits';

describe('editsBetween', () => {
  it('names the label and the properties that differ, a removed one as undefined', () => {
    const shown = { label: 'A', properties: { kept: [1, 2], changed: 1, removed: 'x' } };
    const edited = { label: 'B', properties: { kept: [1, 2], changed: 2, added: null } };
    expect(editsBetween(shown, edited)).toStrictEqual({
      label: 'B',
      properties: { changed: 2, removed: undefined, added: null },
    });
  });

  it('is empty when nothing changed', () => {
    const item = { label: 'A', properties: { a: { b: 1 } } };
    expect(editsBetween(item, structuredClone(item))).toEqual({});
  });
});

describe('saveEdits', () => {
  const now = { id: 'x', label: 'Now', properties: { role: 'old', addedElsewhere: 1, gone: 2 } };
  const makeApi = () => ({
    get: vi.fn<(id: string) => Promise<typeof now>>().mockResolvedValue(now),
    update: vi.fn<(id: string, updates: object) => Promise<typeof now>>().mockResolvedValue(now),
  });

  it('puts the changed properties on the item as it is now', async () => {
    const api = makeApi();
    await saveEdits(api, 'x', { properties: { role: 'new', gone: undefined } });
    expect(api.update).toHaveBeenCalledWith('x', { properties: { role: 'new', addedElsewhere: 1 } });
  });

  it('sends a label alone without reading the item', async () => {
    const api = makeApi();
    await saveEdits(api, 'x', { label: 'New' });
    expect(api.get).not.toHaveBeenCalled();
    expect(api.update).toHaveBeenCalledWith('x', { label: 'New' });
  });

  it('sends nothing when nothing changed', async () => {
    const api = makeApi();
    expect(await saveEdits(api, 'x', {})).toBe(now);
    expect(api.update).not.toHaveBeenCalled();
  });

  it('does not write when the item cannot be read', async () => {
    const api = makeApi();
    api.get.mockRejectedValue(new Error('offline'));
    await expect(saveEdits(api, 'x', { properties: { role: 'new' } })).rejects.toThrow('offline');
    expect(api.update).not.toHaveBeenCalled();
  });
});
