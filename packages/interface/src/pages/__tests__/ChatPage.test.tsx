// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { Routes, Route } from 'react-router';
import { installApiClientMock } from '../../test/mocks/apiClient';
import { installFetchMock } from '../../test/mocks/fetch';
import { installSseFetchMock, makeControlledSseResponse } from '../../test/mocks/sseStream';
import { makeWrapper } from '../../test/renderWithProviders';
import { apiClient } from '../../services/api/client';
import ChatPage from '../ChatPage';

vi.mock('../../services/api/client', () => installApiClientMock());

describe('ChatPage', () => {
  beforeEach(() => {
    installFetchMock();
    // chatApi.listChats unwraps `response.data.data` from the paginated
    // envelope, so the generic `{ data: {} }` default in the mock client
    // yields `undefined` and breaks ChatHeaderBar at render time. Supply a
    // properly-shaped paginated response for the listChats GET.
    vi.mocked(apiClient.get).mockResolvedValue({
      data: { data: [], pagination: { page: 1, page_size: 50, total_items: 0, total_pages: 0 } },
    } as never);
  });

  it('renders the empty-state welcome heading and new-chat control', async () => {
    render(
      <Routes>
        <Route path="/chat" element={<ChatPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/chat'] }) },
    );

    // With the mocked empty chat list (no messages), ChatMessageList renders
    // its empty state: a static "AI Research Assistant" h5 heading. This is
    // proof the page mounted the message area rather than a blank/error
    // screen — a heading that only exists on this page in this state.
    expect(
      await screen.findByRole('heading', { name: /ai research assistant/i }),
    ).toBeInTheDocument();

    // The ChatHeaderBar always exposes the icon-only "New chat" button; its
    // presence proves the header composed correctly with the mocked chats.
    expect(
      screen.getByRole('button', { name: /new chat/i }),
    ).toBeInTheDocument();
  });
});

describe('ChatPage: tool approval questions', () => {
  /** A chat whose running turn asks; the test settles each decision's request itself. */
  async function askInChat() {
    const stream = makeControlledSseResponse();
    installSseFetchMock(() => stream.response);
    const chat = { id: 'c1', title: 'A chat', status: 'completed', messages: [], message_count: 0 };
    vi.mocked(apiClient.get).mockImplementation(((url: string) =>
      Promise.resolve({
        data:
          url === '/chats'
            ? { data: [chat], pagination: { page: 1, page_size: 50, total: 1, total_pages: 1 } }
            : url === '/chats/c1'
              ? chat
              : { verified: true },
      })) as never);
    const decisions: { body: unknown; resolve: () => void; reject: (error: unknown) => void }[] = [];
    vi.mocked(apiClient.post).mockImplementation(((url: string, body: unknown) =>
      url.endsWith('/tool_decision')
        ? new Promise((resolve, reject) => {
            decisions.push({ body, resolve: () => resolve({ data: undefined }), reject });
          })
        : Promise.resolve({ data: { task_id: 't1', status: 'processing' } })) as never);

    render(
      <Routes>
        <Route path="/chat/:chatId" element={<ChatPage />} />
      </Routes>,
      { wrapper: makeWrapper({ initialEntries: ['/chat/c1'] }) },
    );
    const input = await screen.findByPlaceholderText(/ask me anything/i);
    fireEvent.change(input, { target: { value: 'go' } });
    fireEvent.click(await screen.findByRole('button', { name: /^send/i }));

    const ask = (id: string, tool: string) =>
      act(async () => {
        stream.push({
          type: 'tool_approval_required',
          approval_id: id,
          tool_name: tool,
          arguments: {},
        });
      });
    /** Click once the button takes clicks: Approve waits a moment on a new question. */
    const click = async (name: string) => {
      await waitFor(() => expect(screen.getByRole('button', { name })).toBeEnabled());
      fireEvent.click(screen.getByRole('button', { name }));
    };
    return { ask, click, decisions };
  }

  it('shows a question that arrived while the first answer was on its way', async () => {
    const { ask, click, decisions } = await askInChat();
    await ask('q1', 'create_node');
    await screen.findByText('create_node');
    await click('Approve');
    await ask('q2', 'update_node');
    await act(async () => decisions[0].resolve());

    expect(await screen.findByText('update_node')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText('create_node')).not.toBeInTheDocument());
    await click('Reject');
    expect(decisions.map((d) => d.body)).toEqual([
      { approval_id: 'q1', decision: 'approve' },
      { approval_id: 'q2', decision: 'reject' },
    ]);
  });

  it('keeps a question whose answer failed, and the next one behind it', async () => {
    const { ask, click, decisions } = await askInChat();
    await ask('q1', 'create_node');
    await screen.findByText('create_node');
    await click('Approve');
    await ask('q2', 'update_node');
    await act(async () => decisions[0].reject(new Error('network down')));

    expect(await screen.findByText('network down')).toBeInTheDocument();
    expect(screen.getByText('create_node')).toBeInTheDocument();
    await click('Approve');
    await act(async () => decisions[1].resolve());
    expect(decisions[1].body).toEqual({ approval_id: 'q1', decision: 'approve' });
    expect(await screen.findByText('update_node')).toBeInTheDocument();
  });
});
