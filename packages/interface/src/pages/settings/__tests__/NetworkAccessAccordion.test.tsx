// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { beforeEach, describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { installApiClientMock } from '../../../test/mocks/apiClient';
import { makeWrapper } from '../../../test/renderWithProviders';
import { settingsApi, type AccessHint } from '../../../services/api/settings';
import NetworkAccessAccordion from '../NetworkAccessAccordion';
import type { Settings } from '../../../types';

vi.mock('../../../services/api/client', () => installApiClientMock());

type Security = NonNullable<Settings['security']>;
const NAMES = ['localhost', '127.0.0.1', '::1'];
const BOX = /let other computers on my home network/i;

const hint = vi.spyOn(settingsApi, 'getAccessHint');
beforeEach(() => hint.mockReset());

async function show(security: Partial<Security>, reached: Partial<AccessHint> = {}) {
  hint.mockResolvedValue({
    request_host: 'localhost',
    is_loopback: true,
    in_container: false,
    published_on: 'unknown',
    would_lose_access: false,
    ...reached,
  });
  const setSettings = vi.fn();
  const settings = {
    security: {
      network_access: 'this_computer',
      allow_external_access: false,
      allowed_hosts: NAMES,
      ...security,
    },
  } as unknown as Settings;
  render(<NetworkAccessAccordion settings={settings} setSettings={setSettings} />, {
    wrapper: makeWrapper(),
  });
  await waitFor(() => expect(hint).toHaveBeenCalled());
  await userEvent.click(screen.getByRole('button', { name: /network access/i }));
  await screen.findByText('Names Chaos Cypher answers to');
  return setSettings;
}

const saved = (setSettings: ReturnType<typeof vi.fn>) =>
  (setSettings.mock.calls[0]?.[0] as Settings).security;

describe('NetworkAccessAccordion', () => {
  it.each([
    ['this_computer', 'Only this computer', false],
    ['home_network', 'Home network', true],
  ] as const)('shows the answer %s', async (network_access, label, ticked) => {
    await show({ network_access });
    expect(screen.getByText(label)).toBeInTheDocument();
    const box = screen.getByRole('checkbox', { name: BOX });
    expect((box as HTMLInputElement).checked).toBe(ticked);
    expect(screen.getByText(/when it is started again/i)).toBeInTheDocument();
  });

  it('lets the home network in with a key press', async () => {
    const setSettings = await show({}, { request_host: '192.168.1.5' });
    screen.getByRole('checkbox', { name: BOX }).focus();
    await userEvent.keyboard(' ');
    expect(saved(setSettings)).toEqual({
      network_access: 'home_network',
      allow_external_access: false,
      allowed_hosts: NAMES,
    });
  });

  it('shows and saves nothing when the settings came without the section', () => {
    hint.mockResolvedValue({} as AccessHint);
    const setSettings = vi.fn();
    const { container } = render(
      <NetworkAccessAccordion settings={{} as Settings} setSettings={setSettings} />,
      { wrapper: makeWrapper() },
    );
    expect(container).toBeEmptyDOMElement();
    expect(setSettings).not.toHaveBeenCalled();
  });

  it('says that a public address opens it to the internet', async () => {
    await show({});
    expect(screen.getByText(/public internet address/i)).toBeInTheDocument();
  });

  it('leaves an installation from before the question alone until one is chosen', async () => {
    const setSettings = await show(
      { network_access: 'unanswered', allow_external_access: true },
      { request_host: 'nas.lan', is_loopback: false },
    );
    expect(screen.getByText('Not chosen yet')).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: BOX })).toBeNull();
    expect(screen.getByLabelText('Answer to any name')).toBeChecked();
    // The old text said "only the machine running it can reach it", which was never so.
    expect(screen.getByText(/does not keep other computers out/i)).toBeInTheDocument();
    expect(setSettings).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'My home network too' }));
    expect(saved(setSettings)).toEqual({
      network_access: 'home_network',
      allow_external_access: false,
      allowed_hosts: [...NAMES, 'nas.lan'],
    });
  });

  it('says so when the port and the answer do not fit', async () => {
    await show({}, { in_container: true, published_on: 'network' });
    expect(await screen.findByText(/port is open to your network\./i)).toBeInTheDocument();
    expect(screen.queryByText(/when it is started again/i)).toBeNull();
  });
});
