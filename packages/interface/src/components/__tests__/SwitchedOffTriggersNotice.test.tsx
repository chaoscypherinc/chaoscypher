// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { makeWrapper } from '../../test/renderWithProviders';
import { apiClient } from '../../services/api/client';
import SwitchedOffTriggersNotice from '../SwitchedOffTriggersNotice';

vi.mock('../../services/api/client', () => installApiClientMock());

const mockedApiClient = apiClient as unknown as ReturnType<typeof installApiClientMock>['apiClient'];

function serve(names: string[], total = names.length) {
  const triggers = names.map((name) => ({ id: `id-${name}`, name, workflow_id: `wf-${name}` }));
  mockedApiClient.get.mockImplementation((url: string, config?: { params?: unknown }) => {
    if (url !== '/triggers') return Promise.resolve({ data: {} });
    expect(config?.params).toEqual({ switched_off_by_update: true, page_size: 100 });
    return Promise.resolve({ data: { data: triggers, pagination: { total } } });
  });
}

describe('SwitchedOffTriggersNotice', () => {
  it('says how many, why and where to switch them on, until it is closed', async () => {
    serve(['Mail', 'Weather']);
    mockedApiClient.patch.mockResolvedValue({ data: {} });
    render(<SwitchedOffTriggersNotice />, { wrapper: makeWrapper() });

    const notice = await screen.findByRole('alert');
    expect(notice.textContent).toContain('switched off 2 triggers: Mail, Weather.');
    expect(notice.textContent).toContain('steps that could not run before');
    expect(screen.getByRole('link', { name: 'Mail' }).getAttribute('href')).toBe(
      '/automations/builder/wf-Mail',
    );

    serve([]);
    fireEvent.click(screen.getByRole('button', { name: 'Leave them off' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    expect(mockedApiClient.patch.mock.calls).toEqual([
      ['/triggers/id-Mail', { switched_off_by_update: false }],
      ['/triggers/id-Weather', { switched_off_by_update: false }],
    ]);
  });

  it('names five and counts the rest', async () => {
    serve(['A', 'B', 'C', 'D', 'E', 'F'], 120);
    render(<SwitchedOffTriggersNotice />, { wrapper: makeWrapper() });

    const notice = await screen.findByRole('alert');
    expect(notice.textContent).toContain('switched off 120 triggers: A, B, C, D, E and 115 more.');
  });

  it('is not there when nothing was switched off', async () => {
    serve([]);
    render(<SwitchedOffTriggersNotice />, { wrapper: makeWrapper() });
    await waitFor(() => expect(mockedApiClient.get).toHaveBeenCalledWith('/triggers', expect.anything()));
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
