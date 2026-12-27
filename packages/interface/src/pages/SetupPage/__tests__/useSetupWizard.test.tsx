// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { MemoryRouter } from 'react-router';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, renderHook, act, screen, waitFor } from '@testing-library/react';

// A logged-in user gives the wizard its per-user sessionStorage key.
vi.mock('../../../contexts/useAuth', () => ({
  useAuth: () => ({ user: { username: 'alice' }, isAuthenticated: true }),
}));
// The provider form of step 1 is not what these tests look at.
vi.mock('../../settings/LLMProviderTab', () => ({ default: () => null }));
// Keep the cloud-model / preset seeding effects inert so the test is
// deterministic and offline.
vi.mock('../../../services/api/settings', () => ({
  settingsApi: {
    getCloudModels: vi.fn().mockResolvedValue({ providers: {} }),
    listPresets: vi.fn().mockResolvedValue({ presets: [] }),
    update: vi.fn().mockResolvedValue({}),
  },
}));

vi.mock('../../../services/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../services/api/client')>()),
  apiClient: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { useSetupWizard } from '../useSetupWizard';
import { apiClient } from '../../../services/api/client';
import { SettingsProvider } from '../../../contexts/SettingsContext';
import { fakeSettings, makeWrapper } from '../../../test/renderWithProviders';
import type { Settings } from '../../../types';
import SetupPage from '../../SetupPage';

const SESSION_KEY = 'setup-wizard-state:alice';
const mockGet = vi.mocked(apiClient.get);

// Names no build ever shipped, so a value written into the wizard cannot pass.
const EMBEDDING_MODELS = {
  curated: [],
  cloud: {},
  defaults: {
    ollama: { model: 'server-says-ollama:1b', dimensions: 111 },
    local: { model: 'server/says-local', dimensions: 222 },
  },
};

beforeEach(() => {
  sessionStorage.clear();
  mockGet.mockClear();
  mockGet.mockImplementation((url: string) =>
    Promise.resolve({ data: url === '/settings/embedding/models' ? EMBEDDING_MODELS : {} }) as never,
  );
});

describe('useSetupWizard — the embedding model it starts from', () => {
  it('is the one the server names for the chat provider', async () => {
    const { result } = renderHook(() => useSetupWizard({ initialStep: 1 }), {
      wrapper: makeWrapper(),
    });

    await waitFor(() =>
      expect(result.current.working?.embedding).toMatchObject({
        provider: 'ollama',
        model: 'server-says-ollama:1b',
      }),
    );
    expect(result.current.working?.search.vector_dimensions).toBe(111);

    act(() => {
      const w = result.current.working!;
      result.current.setWorking({ ...w, llm: { ...w.llm, chat_provider: 'openai' } });
    });
    await waitFor(() =>
      expect(result.current.working?.embedding).toMatchObject({
        provider: 'local',
        model: 'server/says-local',
      }),
    );
    expect(result.current.working?.search.vector_dimensions).toBe(222);
  });

  it('is waited for: Continue does not leave step 1 before the answer, and then takes it along', async () => {
    let answer!: (value: unknown) => void;
    mockGet.mockImplementation(
      () => new Promise((resolve) => { answer = resolve; }) as never,
    );
    const { result } = renderHook(() => useSetupWizard({ initialStep: 1 }), {
      wrapper: makeWrapper(),
    });
    await waitFor(() => expect(result.current.working).not.toBeNull());

    await act(() => result.current.continueStep());
    expect(result.current.step).toBe(1);
    expect(result.current.awaitingEmbeddingDefaults).toBe(true);

    await act(async () => answer({ data: EMBEDDING_MODELS }));
    await waitFor(() => expect(result.current.awaitingEmbeddingDefaults).toBe(false));
    await act(() => result.current.continueStep());
    expect(result.current.step).toBe(2);
    expect(result.current.working?.embedding.model).toBe('server-says-ollama:1b');
    expect(result.current.embeddingStaysLocal).toBe(false);
  });

  it('stays local when the answer fails, says so for an Ollama chat only, and lets Continue go on', async () => {
    mockGet.mockRejectedValue(new Error('down'));
    const { result } = renderHook(() => useSetupWizard({ initialStep: 1 }), {
      wrapper: makeWrapper(),
    });
    await waitFor(() => expect(result.current.awaitingEmbeddingDefaults).toBe(false));
    const choose = (chat_provider: 'ollama' | 'openai') =>
      act(() => {
        const w = result.current.working!;
        result.current.setWorking({
          ...w,
          llm: { ...w.llm, chat_provider },
          embedding: { ...w.embedding, provider: 'local' },
        });
      });

    choose('openai');
    expect(result.current.embeddingStaysLocal).toBe(false);
    choose('ollama');
    expect(result.current.embeddingStaysLocal).toBe(true);

    await act(() => result.current.continueStep());
    expect(result.current.step).toBe(2);
    expect(result.current.working?.embedding.provider).toBe('local');
  });

  it('holds the Continue button until the read ends, then shows the one line after a failure', async () => {
    let fail!: (reason: Error) => void;
    mockGet.mockImplementation(
      () => new Promise((_resolve, reject) => { fail = reject; }) as never,
    );
    const localEmbedding: Settings = {
      ...fakeSettings,
      embedding: { ...fakeSettings.embedding, provider: 'local' },
    };
    render(
      <SettingsProvider settings={localEmbedding} refreshSettings={async () => {}}>
        <SetupPage />
      </SettingsProvider>,
      { wrapper: makeWrapper() },
    );
    const line = /embeddings stay on the built-in local model/i;
    expect(await screen.findByRole('button', { name: 'Continue' })).toBeDisabled();
    expect(screen.queryByText(line)).not.toBeInTheDocument();

    await waitFor(() => expect(mockGet).toHaveBeenCalledWith('/settings/embedding/models'));
    await act(async () => fail(new Error('down')));
    expect(await screen.findByText(line)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled();
  });

  it('is not asked for before the settings have loaded (there is no account to ask with)', async () => {
    const queryClient = new QueryClient();
    renderHook(() => useSetupWizard(), {
      wrapper: ({ children }) => (
        <MemoryRouter>
          <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
        </MemoryRouter>
      ),
    });
    await act(async () => {});
    expect(mockGet).not.toHaveBeenCalledWith('/settings/embedding/models');
  });
});

describe('useSetupWizard — sessionStorage secret handling', () => {
  it('never persists a typed API key to sessionStorage', async () => {
    const { result } = renderHook(() => useSetupWizard({ initialStep: 1 }), {
      wrapper: makeWrapper(),
    });

    // The seed-from-context effect populates the working draft.
    await waitFor(() => expect(result.current.working).not.toBeNull());

    act(() => {
      const w = result.current.working;
      if (!w) throw new Error('working draft not seeded');
      result.current.setWorking({
        ...w,
        llm: { ...w.llm, openai_api_key: 'sk-LEAK-123' },
      });
    });

    // The draft itself carries the key (so Finish can PATCH it)...
    await waitFor(() => expect(result.current.working?.llm.openai_api_key).toBe('sk-LEAK-123'));

    // ...but it must never reach sessionStorage in cleartext.
    const stored = sessionStorage.getItem(SESSION_KEY);
    expect(stored).not.toBeNull();
    expect(stored).not.toContain('sk-LEAK-123');
    expect(JSON.parse(stored as string).llm.openai_api_key).toBeUndefined();
  });
});
