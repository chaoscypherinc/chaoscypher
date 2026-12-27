// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * While an answer streams, only its own bubble may render its markdown again,
 * and the bubble shows the tool timings that have arrived so far.
 */

import { createRef } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { ThemeProvider, createTheme } from '@mui/material';
import type { ChatMessage } from '../../../types';

const rendered = vi.hoisted(() => [] as string[]);

vi.mock('../../../components/chat', () => ({
  ChatMarkdown: ({ content }: { content: string }) => {
    rendered.push(content);
    return <span>{content}</span>;
  },
}));

import ChatMessageList from '../ChatMessageList';
import { normalizeMessages } from '../hooks/normalizeMessages';

const theme = createTheme({ palette: { mode: 'dark' } });

beforeEach(() => {
  rendered.length = 0;
  window.HTMLElement.prototype.scrollIntoView = vi.fn();
});

/** The list as ChatPage renders it: raw cache messages, new handlers each time. */
function page(messages: ChatMessage[], onEditMessage = vi.fn()) {
  return (
    <MemoryRouter>
      <ThemeProvider theme={theme}>
        <ChatMessageList
          messages={normalizeMessages(messages)}
          loading
          contextInfo={null}
          onQuickAction={() => undefined}
          onRegenerate={() => undefined}
          onEditMessage={onEditMessage}
          messagesEndRef={endRef}
        />
      </ThemeProvider>
    </MemoryRouter>
  );
}
const endRef = createRef<HTMLDivElement>();

describe('ChatMessageList while an answer streams', () => {
  it('renders only the streaming bubble again', () => {
    const history: ChatMessage[] = [
      { role: 'user', content: 'first question' },
      // Two rows of one turn: shown as one merged bubble.
      { role: 'assistant', content: 'looking it up', chunk_citations: {} } as ChatMessage,
      { role: 'tool', content: '{}', tool_call_id: 't1' },
      { role: 'assistant', content: 'first answer' },
      { role: 'user', content: 'second question' },
    ];
    const { rerender } = render(page([...history, { role: 'assistant', content: 'str' }]));
    expect(rendered).toContain('looking it up\n\nfirst answer');

    rendered.length = 0;
    rerender(page([...history, { role: 'assistant', content: 'streamed' }]));
    expect([...new Set(rendered)]).toEqual(['streamed']);
  });

  it('shows the time of a finished tool before the answer is done', () => {
    render(
      page([
        { role: 'user', content: 'question' },
        {
          role: 'assistant',
          content: 'so far',
          tool_calls: [{ id: 't1', function: { name: 'search', arguments: '{}' } }],
          extra_metadata: {
            streaming_timing: { tool_calls: [{ tool_call_id: 't1', duration_ms: 1500 }] },
          },
        },
      ]),
    );
    fireEvent.click(screen.getByText(/1 Tool/));
    expect(screen.getByText(/1\.5\s?s|1500\s?ms/)).toBeInTheDocument();
  });
});
