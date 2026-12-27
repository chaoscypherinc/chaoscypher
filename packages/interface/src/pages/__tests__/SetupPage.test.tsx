// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { fakeSettings, makeWrapper } from '../../test/renderWithProviders';
import SetupPage from '../SetupPage';
import AccountStep from '../SetupPage/AccountStep';
import {
  embeddingStepHasMinimumInput,
  llmStepHasMinimumInput,
} from '../SetupPage/wizardHelpers';
import type { Settings } from '../../types';
import { authApi } from '../../services/api/auth';
import { settingsApi, type AccessHint } from '../../services/api/settings';
import {
  forgetSetupCode,
  setupCodeFromAddress,
  takeSetupCodeFromAddress,
} from '../../utils/setupCode';

vi.mock('../../services/api/client', () => installApiClientMock());

describe('SetupPage', () => {
  it('renders without throwing', async () => {
    const { container } = render(
      <Routes>
        <Route path="/setup" element={<SetupPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/setup'] }) },
    );
    await waitFor(() => expect(container).toBeTruthy());
  });

  it('renders the three-step wizard outline', async () => {
    render(
      <Routes>
        <Route path="/setup" element={<SetupPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/setup'] }) },
    );
    await waitFor(() => expect(screen.getByText('Account')).toBeInTheDocument());
    expect(screen.getByText('LLM Provider')).toBeInTheDocument();
    expect(screen.getByText('Embeddings')).toBeInTheDocument();
    // Tool Approval used to be its own step; it now lives at the bottom of
    // the LLM Provider tab, so it's not a stepper label anymore.
    expect(screen.queryByText('Tool Approval')).not.toBeInTheDocument();
  });

  it('shows the account form on initial mount with no Skip button', async () => {
    render(
      <Routes>
        <Route path="/setup" element={<SetupPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/setup'] }) },
    );
    await waitFor(() => expect(screen.getByLabelText(/^username/i)).toBeInTheDocument());
    expect(screen.getByLabelText(/^password/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/confirm password/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /create account/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^skip$/i })).not.toBeInTheDocument();
  });
});

describe('llmStepHasMinimumInput', () => {
  const withLlm = (overrides: Partial<Settings['llm']>): Settings => ({
    ...fakeSettings,
    llm: { ...fakeSettings.llm, ...overrides },
  });

  it('ollama: requires URL, VRAM preset, AND chat model', () => {
    const enabledInstance = [
      { id: '1', name: 'p', base_url: 'http://h:11434', enabled: true, healthy: true },
    ];

    // Missing everything
    expect(
      llmStepHasMinimumInput(
        withLlm({ chat_provider: 'ollama', ollama_instances: [], ollama_chat_model: '' }),
      ),
    ).toBe(false);

    // Has URL only
    expect(
      llmStepHasMinimumInput(
        withLlm({
          chat_provider: 'ollama',
          ollama_instances: enabledInstance,
          ollama_chat_model: '',
          ollama_quick_preset: null,
        }),
      ),
    ).toBe(false);

    // Has URL + chat model, missing preset
    expect(
      llmStepHasMinimumInput(
        withLlm({
          chat_provider: 'ollama',
          ollama_instances: enabledInstance,
          ollama_chat_model: 'phi4:14b',
          ollama_quick_preset: null,
        }),
      ),
    ).toBe(false);

    // Has URL + preset, missing chat model
    expect(
      llmStepHasMinimumInput(
        withLlm({
          chat_provider: 'ollama',
          ollama_instances: enabledInstance,
          ollama_chat_model: '',
          ollama_quick_preset: 'vram_16gb',
        }),
      ),
    ).toBe(false);

    // All three: passes
    expect(
      llmStepHasMinimumInput(
        withLlm({
          chat_provider: 'ollama',
          ollama_instances: enabledInstance,
          ollama_chat_model: 'phi4:14b',
          ollama_quick_preset: 'vram_16gb',
        }),
      ),
    ).toBe(true);
  });

  it('openai: requires api key + chat model', () => {
    expect(
      llmStepHasMinimumInput(
        withLlm({ chat_provider: 'openai', openai_api_key: '', openai_chat_model: 'gpt-4' }),
      ),
    ).toBe(false);
    expect(
      llmStepHasMinimumInput(
        withLlm({ chat_provider: 'openai', openai_api_key: 'sk-x', openai_chat_model: '' }),
      ),
    ).toBe(false);
    expect(
      llmStepHasMinimumInput(
        withLlm({ chat_provider: 'openai', openai_api_key: 'sk-x', openai_chat_model: 'gpt-4' }),
      ),
    ).toBe(true);
  });
});

describe('embeddingStepHasMinimumInput', () => {
  const withEmbed = (
    embedOverrides: Partial<Settings['embedding']>,
    searchOverrides: Partial<Settings['search']> = {},
  ): Settings => ({
    ...fakeSettings,
    embedding: { ...fakeSettings.embedding, ...embedOverrides },
    search: { ...fakeSettings.search, vector_dimensions: 1024, ...searchOverrides },
  });

  it('rejects when model is empty', () => {
    expect(embeddingStepHasMinimumInput(withEmbed({ provider: 'local', model: '' }))).toBe(false);
  });

  it('rejects when dimensions is non-positive', () => {
    expect(
      embeddingStepHasMinimumInput(
        withEmbed({ provider: 'local', model: 'foo' }, { vector_dimensions: 0 }),
      ),
    ).toBe(false);
  });

  it.each(['openai', 'gemini'] as const)('%s: requires its own key', (provider) => {
    expect(
      embeddingStepHasMinimumInput(
        withEmbed({ provider, model: 'text-embedding-3-small' }),
      ),
    ).toBe(false);
    expect(
      embeddingStepHasMinimumInput(
        withEmbed({ provider, model: 'text-embedding-3-small', [`${provider}_api_key`]: 'sk-x' }),
      ),
    ).toBe(true);
  });

  it('local: passes with model + dimensions', () => {
    expect(
      embeddingStepHasMinimumInput(
        withEmbed({ provider: 'local', model: 'Qwen/Qwen3-Embedding-0.6B' }),
      ),
    ).toBe(true);
  });
});

const BOX = /let other computers on my home network/i;
const HERE: AccessHint = {
  request_host: 'localhost',
  is_loopback: true,
  in_container: false,
  published_on: 'unknown',
  would_lose_access: false,
};

describe('AccountStep: who may reach the installation', () => {
  const setup = vi.spyOn(authApi, 'setup');
  const hint = vi.spyOn(settingsApi, 'getAccessHint');
  const status = vi.spyOn(authApi, 'getStatus');

  beforeEach(() => {
    setup.mockReset().mockResolvedValue({ username: 'admin' });
    hint.mockReset().mockResolvedValue(HERE);
    status.mockReset().mockResolvedValue({
      setup_needed: true,
      setup_code_needed: false,
      authenticated: false,
      username: null,
    });
  });
  afterEach(() => forgetSetupCode());

  async function open(over: Partial<AccessHint> = {}, codeNeeded = false) {
    hint.mockResolvedValue({ ...HERE, ...over });
    status.mockResolvedValue({
      setup_needed: true,
      setup_code_needed: codeNeeded,
      authenticated: false,
      username: null,
    });
    const onComplete = vi.fn();
    render(<AccountStep onComplete={onComplete} />, { wrapper: makeWrapper() });
    await screen.findByLabelText(/^username/i);
    await waitFor(() => expect(hint).toHaveBeenCalled());
    return onComplete;
  }

  function fill() {
    fireEvent.change(screen.getByLabelText(/^username/i), { target: { value: 'admin' } });
    for (const label of [/^password/i, /confirm password/i]) {
      fireEvent.change(screen.getByLabelText(label), { target: { value: 'a-Password-1' } });
    }
  }

  const refuse = (error: string) =>
    Object.assign(new Error(error), { response: { status: 403, data: { error, message: error } } });

  it('is not ticked, also for a person on another device', async () => {
    await open({ request_host: '192.168.1.5', is_loopback: false, would_lose_access: true });
    expect(await screen.findByText(/you are on another device/i)).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: BOX })).not.toBeChecked();
  });

  it('sends the answer with the account', async () => {
    const onComplete = await open();
    fill();
    fireEvent.click(screen.getByRole('button', { name: /create account/i }));
    await waitFor(() => expect(onComplete).toHaveBeenCalled());
    expect(setup).toHaveBeenCalledWith({
      username: 'admin',
      password: 'a-Password-1', // pragma: allowlist secret
      network_access: 'this_computer',
    });
  });

  it('works with the keyboard alone', async () => {
    const user = userEvent.setup();
    const onComplete = await open();
    await user.click(screen.getByLabelText(/^username/i));
    await user.keyboard('admin');
    await user.tab();
    await user.keyboard('a-Password-1');
    await user.tab();
    await user.keyboard('a-Password-1');
    await user.tab();
    const box = screen.getByRole('checkbox', { name: BOX });
    expect(box).toHaveFocus();
    expect(box).toHaveAccessibleDescription(/only the computer chaos cypher runs on/i);
    await user.keyboard(' ');
    expect(box).toBeChecked();
    await user.tab();
    expect(screen.getByRole('button', { name: /create account/i })).toHaveFocus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(onComplete).toHaveBeenCalled());
    expect(setup.mock.calls[0]?.[0].network_access).toBe('home_network');
  });

  it('asks a second time before it locks this device out, and then says where to go on', async () => {
    const user = userEvent.setup();
    const onComplete = await open({ would_lose_access: true });
    fill();
    await screen.findByText(/you are on another device/i);
    await user.click(screen.getByRole('button', { name: /create account/i }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('cc-cortex network-access home-network');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(setup).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: /create account/i }));
    await user.click(await screen.findByRole('button', { name: /lock out this device/i }));
    expect(await screen.findByText(/go on with the setup there/i)).toBeInTheDocument();
    expect(setup.mock.calls[0]?.[0].accept_losing_access).toBe(true);
    expect(onComplete).not.toHaveBeenCalled();
  });

  it('asks for the setup code where one is needed', async () => {
    const onComplete = await open({}, true);
    const field = await screen.findByLabelText(/setup code/i);
    fill();
    expect(screen.getByRole('button', { name: /create account/i })).toBeDisabled();
    fireEvent.change(field, { target: { value: ' abcde-12345 ' } });
    fireEvent.click(screen.getByRole('button', { name: /create account/i }));
    await waitFor(() => expect(onComplete).toHaveBeenCalled());
    expect(setup.mock.calls[0]?.[0].setup_code).toBe('abcde-12345');
  });

  it('brings the field up when the server asks for the code after all', async () => {
    await open();
    setup.mockRejectedValueOnce(refuse('SETUP_CODE_NEEDED'));
    fill();
    fireEvent.click(screen.getByRole('button', { name: /create account/i }));
    expect(await screen.findByLabelText(/setup code/i)).toBeInTheDocument();
  });

  it.each([
    // [ticked, where the port is published, what the note says]
    [true, 'this_computer', /open to this computer only/i],
    [false, 'network', /port is open to your network\./i],
    [false, 'unknown', /does not say where the port is published/i],
  ] as const)('ticked %s with the port on %s shows the change', async (ticked, on, says) => {
    await open({ in_container: true, published_on: on });
    if (ticked) fireEvent.click(screen.getByRole('checkbox', { name: BOX }));
    const note = (await screen.findByText(says)).closest('[role="status"]');
    expect(note).toHaveTextContent('-p 127.0.0.1:80:80 -p 127.0.0.1:443:443');
    expect(note).toHaveTextContent('-p 80:80 -p 443:443');
    expect(note).toHaveTextContent('-e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1');
    expect(note).toHaveTextContent(`CHAOSCYPHER_BIND=${ticked ? '0.0.0.0' : '127.0.0.1'}`);
  });

  it.each([
    [true, 'network'],
    [false, 'this_computer'],
  ] as const)('ticked %s with the port on %s fits and says nothing', async (ticked, on) => {
    await open({ in_container: true, published_on: on });
    if (ticked) fireEvent.click(screen.getByRole('checkbox', { name: BOX }));
    await waitFor(() => expect(screen.queryByText(/start the container again/i)).toBeNull());
  });
});

describe('the setup code in the address', () => {
  it('is taken out before anything can keep it', () => {
    window.history.replaceState(null, '', '/setup?cc-boot=1#code=ABCDE-12345');
    takeSetupCodeFromAddress();
    expect(setupCodeFromAddress()).toBe('ABCDE-12345');
    expect(window.location.href).not.toContain('ABCDE');
    expect(window.location.search).toBe('?cc-boot=1');
    expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain('ABCDE');
    forgetSetupCode();
    expect(setupCodeFromAddress()).toBe('');
    window.history.replaceState(null, '', '/');
  });

  it('leaves another fragment and a broken code alone', () => {
    window.history.replaceState(null, '', '/x#section');
    takeSetupCodeFromAddress();
    expect(window.location.hash).toBe('#section');
    window.history.replaceState(null, '', '/x#code=%E0%A4%A');
    takeSetupCodeFromAddress();
    expect(setupCodeFromAddress()).toBe('');
    expect(window.location.hash).toBe('');
    window.history.replaceState(null, '', '/');
  });
});
