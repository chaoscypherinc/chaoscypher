// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createStreamTextBatcher, TEXT_BATCH_MS } from '../streamTextBatcher';

const content = (accumulated: string) => ({ type: 'content', accumulated });
const thinking = (text: string) => ({ type: 'thinking_delta', thinking: text });

describe('createStreamTextBatcher', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('passes on the newest text once per interval', () => {
    const dispatch = vi.fn();
    const text = createStreamTextBatcher(dispatch);
    ['a', 'ab', 'abc'].forEach((t) => text.push(content(t)));
    text.push(thinking('hm'));
    expect(dispatch).not.toHaveBeenCalled();
    vi.advanceTimersByTime(TEXT_BATCH_MS);
    expect(dispatch.mock.calls.map((c) => c[0])).toEqual([content('abc'), thinking('hm')]);

    text.push(content('abcd'));
    vi.advanceTimersByTime(TEXT_BATCH_MS);
    expect(dispatch).toHaveBeenLastCalledWith(content('abcd'));
  });

  it('passes on waiting text before any other event, without delay', () => {
    const dispatch = vi.fn();
    const text = createStreamTextBatcher(dispatch);
    text.push(content('first part'));
    text.push({ type: 'iteration_progress' });
    text.push(content('second part'));
    text.push({ type: 'done' });
    expect(dispatch.mock.calls.map((c) => c[0])).toEqual([
      content('first part'),
      { type: 'iteration_progress' },
      content('second part'),
      { type: 'done' },
    ]);
    vi.advanceTimersByTime(TEXT_BATCH_MS);
    expect(dispatch).toHaveBeenCalledTimes(4);
  });

  it('flush passes the rest on, discard drops it', () => {
    const dispatch = vi.fn();
    const text = createStreamTextBatcher(dispatch);
    text.push(content('kept'));
    text.flush();
    text.push(content('dropped'));
    text.discard();
    vi.advanceTimersByTime(TEXT_BATCH_MS);
    expect(dispatch.mock.calls.map((c) => c[0])).toEqual([content('kept')]);
  });
});
