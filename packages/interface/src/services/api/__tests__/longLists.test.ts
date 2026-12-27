// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The tool, trigger and workflow lists are filtered, grouped and counted in the
 * page, so their services give every item, however many pages the server cuts
 * the list into.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { installApiClientMock } from '../../../test/mocks/apiClient';
import { pageOf, rowsOf } from '../../../test/mocks/listEndpoint';
import { apiClient } from '../client';
import { toolsApi } from '../tools';
import { triggersApi } from '../triggers';
import { workflowsApi } from '../workflows';

vi.mock('../client', () => installApiClientMock());

const get = (apiClient as unknown as ReturnType<typeof installApiClientMock>['apiClient']).get;

type Params = { page?: number; page_size?: number };

const LISTS = [
  { endpoint: '/tools', list: () => toolsApi.list({ is_active: true }), filter: { is_active: true } },
  { endpoint: '/triggers', list: () => triggersApi.list({ enabled: true }), filter: { enabled: true } },
  { endpoint: '/workflows', list: () => workflowsApi.list({ is_system: false }), filter: { is_system: false } },
];

describe.each(LISTS)('the $endpoint list', ({ endpoint, list, filter }) => {
  const rows = rowsOf(230, (n) => ({ id: `row-${n}` }));

  beforeEach(() => {
    get.mockReset();
  });

  // 40: a server whose largest page is smaller than the page asked for.
  it.each([1000, 40])('has every item when the server gives at most %i a page', async (maxPageSize) => {
    get.mockImplementation((_url: string, config?: { params?: Params }) =>
      Promise.resolve(pageOf(rows, config?.params, maxPageSize)),
    );

    const items = await list();

    expect(items.map((item) => item.id)).toEqual(rows.map((row) => row.id));
    for (const [url, config] of get.mock.calls) {
      expect(url).toBe(endpoint);
      expect(config.params).toMatchObject(filter);
    }
  });
});
