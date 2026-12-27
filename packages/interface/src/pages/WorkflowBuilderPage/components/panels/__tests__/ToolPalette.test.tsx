// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * ToolPalette smoke tests.
 *
 * Pins the palette's behaviour across the TanStack Query migration: it loads
 * system tools and groups them into category accordions, filters by the search
 * box, and on load failure says so and offers another try. Mocks at the apiClient layer so the real service modules and query
 * hooks run unchanged.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { installApiClientMock } from '../../../../../test/mocks/apiClient';
import { makeWrapper } from '../../../../../test/renderWithProviders';
import { ToolPalette } from '../ToolPalette';
import { apiClient } from '../../../../../services/api/client';

vi.mock('../../../../../services/api/client', () => installApiClientMock());

const mockedApiClient = apiClient as unknown as ReturnType<
  typeof installApiClientMock
>['apiClient'];

const AI_TOOL = {
  id: 'ai.prompt',
  category: 'ai',
  icon: null,
  name: 'AI Prompt',
  description: 'Run an AI prompt',
  input_schema: {},
  output_schema: {},
  version: '1.0.0',
  is_active: true,
};

function renderPalette() {
  return render(<ToolPalette onClose={() => {}} />, { wrapper: makeWrapper() });
}

describe('ToolPalette', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('loads system tools and renders their category accordion', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/tools/system') return Promise.resolve({ data: [AI_TOOL] });
      return Promise.resolve({ data: {} });
    });
    renderPalette();

    // Category accordion header for the AI tool.
    expect(await screen.findByText('AI Tools')).toBeTruthy();
  });

  it('filters tools by the search query', async () => {
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url === '/tools/system') return Promise.resolve({ data: [AI_TOOL] });
      return Promise.resolve({ data: {} });
    });
    renderPalette();

    await screen.findByText('AI Tools');

    const search = screen.getByPlaceholderText('Search tools...');
    fireEvent.change(search, { target: { value: 'no-such-tool' } });

    await waitFor(() => {
      expect(screen.getByText('No tools match your search.')).toBeTruthy();
    });
  });

  it('offers no tools but another try when they cannot be loaded', async () => {
    let fails = true;
    mockedApiClient.get.mockImplementation((url: string) => {
      if (url !== '/tools/system') return Promise.resolve({ data: {} });
      return fails ? Promise.reject(new Error('boom')) : Promise.resolve({ data: [AI_TOOL] });
    });
    renderPalette();

    expect(await screen.findByText(/Could not load tools: boom/)).toBeTruthy();
    expect(screen.queryByText('AI Tools')).toBeNull();
    expect(screen.queryByText('No tools available.')).toBeNull();
    // The triggers come from the page, not the server.
    expect(screen.getByText('Triggers')).toBeTruthy();

    fails = false;
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));

    expect(await screen.findByText('AI Tools')).toBeTruthy();
    expect(screen.queryByText(/Could not load tools/)).toBeNull();
  });
});
