// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { installApiClientMock } from '../../../test/mocks/apiClient';
import { apiClient } from '../client';
import { saveTemplateEdits } from '../templateEdits';
import type { Template } from '../../../types';

vi.mock('../client', () => installApiClientMock());

const property = (name: string, more = {}) => ({ name, display_name: name, property_type: 'string', required: false, ...more });
const shown = {
  id: 't1', name: 'Person', description: null, template_type: 'node', icon: null, color: null,
  properties: [property('a'), property('b'), property('c')],
} as unknown as Template;

/** Save `edited` while the server holds `current`; the body sent, if any. */
async function save(edited: Partial<Template>, current: Partial<Template> = shown) {
  vi.mocked(apiClient.get).mockResolvedValue({ data: { ...shown, ...current } } as never);
  await saveTemplateEdits(shown, { ...shown, ...edited });
  return vi.mocked(apiClient.patch).mock.calls[0]?.[1];
}

describe('saveTemplateEdits', () => {
  beforeEach(() => vi.clearAllMocks());

  it('sends nothing when nothing changed', async () => {
    expect(await save({ description: '' })).toBeUndefined();
  });

  it('sends a field that was cleared', async () => {
    const template = { ...shown, description: 'Old', icon: 'Star' } as Template;
    await saveTemplateEdits(template, { ...template, description: '', icon: null });
    expect(apiClient.patch).toHaveBeenCalledWith('/templates/t1', { description: '', icon: null });
  });

  it('keeps the order the person gave the list when nobody else changed it', async () => {
    const properties = [property('c'), property('a'), property('b')];
    expect(await save({ properties })).toEqual({ properties });
  });

  it('lays a change, a removal and an addition over what the list has become', async () => {
    const mine = [property('a', { required: true }), property('c'), property('mine')];
    const theirs = [property('a'), property('b'), property('c', { description: 'theirs' }), property('theirs')];
    expect(await save({ properties: mine }, { properties: theirs })).toEqual({
      properties: [
        property('a', { required: true }),
        property('c', { description: 'theirs' }),
        property('theirs'),
        property('mine'),
      ],
    });
  });

  it('does not bring back a property someone else removed', async () => {
    const mine = [property('a', { required: true }), property('b'), property('c')];
    expect(await save({ properties: mine }, { properties: [property('a'), property('b')] })).toEqual({
      properties: [property('a', { required: true }), property('b')],
    });
  });

  describe('a rename while someone else changed the same thing', () => {
    it('the template: the name just saved stands, and only the name is sent', async () => {
      expect(await save({ name: 'Human' }, { name: 'Individual', description: 'theirs' })).toEqual({ name: 'Human' });
    });

    it('a property they edited: it is there once, under the new name, as the person left it', async () => {
      const mine = [property('born', { required: true }), property('b'), property('c')];
      const theirs = [property('a', { description: 'theirs' }), property('b', { description: 'theirs' }), property('c')];
      expect(await save({ properties: mine }, { properties: theirs })).toEqual({
        properties: [property('b', { description: 'theirs' }), property('c'), property('born', { required: true })],
      });
    });

    it('a property they renamed too: both new names are there and the old one is gone', async () => {
      const mine = [property('born'), property('b'), property('c')];
      const theirs = [property('birthday'), property('b'), property('c')];
      expect(await save({ properties: mine }, { properties: theirs })).toEqual({
        properties: [property('birthday'), property('b'), property('c'), property('born')],
      });
    });
  });
});
