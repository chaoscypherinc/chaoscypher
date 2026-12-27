// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Hand a stream's text events to the page a few times a second instead of
 * once per token.
 *
 * `content` and `thinking_delta` events carry the whole text so far, so only
 * the newest of each matters. Every other event is passed on at once, after
 * the text that came before it.
 */

/** How long a text event waits for a newer one. */
export const TEXT_BATCH_MS = 50;

type StreamEvent = Record<string, unknown>;

interface StreamTextBatcher {
  /** Take the next event of the stream. */
  push: (event: StreamEvent) => void;
  /** Pass on the text that is still waiting (the stream ended). */
  flush: () => void;
  /** Forget the text that is still waiting (the stream was cancelled). */
  discard: () => void;
}

/** Create a batcher that passes events on to `dispatch`. */
export function createStreamTextBatcher(dispatch: (event: StreamEvent) => void): StreamTextBatcher {
  const waiting = new Map<string, StreamEvent>();
  let timer: ReturnType<typeof setTimeout> | null = null;

  const discard = () => {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    waiting.clear();
  };

  const flush = () => {
    const events = [...waiting.values()];
    discard();
    for (const event of events) dispatch(event);
  };

  const push = (event: StreamEvent) => {
    if (event.type === 'content' || event.type === 'thinking_delta') {
      waiting.set(event.type, event);
      timer ??= setTimeout(flush, TEXT_BATCH_MS);
      return;
    }
    flush();
    dispatch(event);
  };

  return { push, flush, discard };
}
