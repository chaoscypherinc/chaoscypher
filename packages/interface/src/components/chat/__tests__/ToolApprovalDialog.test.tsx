// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The approval dialog shows the whole call before a person can allow it.
 *
 * Before: hidden and direction characters stayed raw, a long value ran past
 * the right edge, and "Approve" had the focus, so a stray Enter allowed it.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';

import ToolApprovalDialog from '../ToolApprovalDialog';

function dialog(props: Partial<Parameters<typeof ToolApprovalDialog>[0]> = {}) {
  return (
    <ToolApprovalDialog
      open
      approvalId="a1"
      toolName="create_node"
      arguments={{ label: 'X' }}
      onDecide={vi.fn().mockResolvedValue(undefined)}
      {...props}
    />
  );
}

/** jsdom lays nothing out: give every element this content and window height. */
function layout(scrollHeight: number, clientHeight: number) {
  vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(scrollHeight);
  vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(clientHeight);
}

const approve = () => screen.getByRole('button', { name: 'Approve' });
const reject = () => screen.getByRole('button', { name: 'Reject' });
const call = () => screen.getByRole('region', { name: 'Tool call' });

/** Let the short pause pass in which a new question takes no approval. */
const settle = () => act(() => vi.advanceTimersByTime(600));

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('ToolApprovalDialog', () => {
  it('writes hidden characters of the name and the arguments as escapes', () => {
    render(dialog({ toolName: 'read\u202e_x', arguments: { 'q\u200b': 'a\u202egnp.exe' } }));
    const text = screen.getByRole('dialog').textContent;
    expect(text).toContain('read\\u202e_x');
    expect(text).toContain('"q\\u200b": "a\\u202egnp.exe"');
    expect(text).not.toMatch(/[\u202e\u200b]/);
  });

  it('wraps a long value instead of running past the edge', () => {
    render(dialog({ arguments: { label: 'x'.repeat(500) } }));
    const shown = screen.getByText(/x{500}/);
    expect(shown).toHaveStyle({ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' });
  });

  it('opens with the focus on Reject', () => {
    render(dialog());
    expect(reject()).toHaveFocus();
  });

  it('can be approved without scrolling when the whole call fits', () => {
    const onDecide = vi.fn().mockResolvedValue(undefined);
    layout(300, 300);
    render(dialog({ onDecide }));
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    settle();
    fireEvent.click(approve());
    expect(onDecide).toHaveBeenCalledWith('approve');
  });

  it('does not take the second click of a double click for the next question', () => {
    const onDecide = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(dialog({ onDecide }));
    settle();
    fireEvent.click(approve());
    rerender(dialog({ onDecide, approvalId: 'a2' }));
    fireEvent.click(approve());
    expect(onDecide).toHaveBeenCalledTimes(1);
    expect(reject()).toBeEnabled();
    settle();
    fireEvent.click(approve());
    expect(onDecide).toHaveBeenCalledTimes(2);
  });

  it('counts Approve only after the end of a long call was reached', () => {
    const onDecide = vi.fn().mockResolvedValue(undefined);
    layout(2000, 400);
    render(dialog({ onDecide, arguments: { a: 'x'.repeat(5000), b: 2 } }));

    settle();

    expect(screen.getByRole('status')).toHaveTextContent(/2 arguments, 5,0\d\d characters/);
    expect(approve()).toBeDisabled();
    expect(reject()).toBeEnabled();

    fireEvent.scroll(call(), { target: { scrollTop: 1000 } });
    expect(approve()).toBeDisabled();

    fireEvent.scroll(call(), { target: { scrollTop: 1600 } });
    expect(approve()).toBeEnabled();

    // scrolling back up does not take it away
    fireEvent.scroll(call(), { target: { scrollTop: 0 } });
    fireEvent.click(approve());
    expect(onDecide).toHaveBeenCalledWith('approve');
  });

  it('counts a long tool name into what there is to read', () => {
    layout(2000, 400);
    render(dialog({ toolName: 'n'.repeat(6000), arguments: {} }));
    expect(screen.getByRole('status')).toHaveTextContent('0 arguments, 6,002 characters');
  });

  it('asks to read the next call again', () => {
    layout(2000, 400);
    const { rerender } = render(dialog());
    settle();
    fireEvent.scroll(call(), { target: { scrollTop: 1600 } });
    expect(approve()).toBeEnabled();
    rerender(dialog({ approvalId: 'a2', arguments: { label: 'Y' } }));
    settle();
    expect(approve()).toBeDisabled();
    expect(call().scrollTop).toBe(0);
    expect(reject()).toHaveFocus();
  });
});
