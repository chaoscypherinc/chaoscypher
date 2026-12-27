// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The state of each chat's running turn, kept per chat.
 *
 * Several chats can have a turn in flight at once (ask in chat A, switch to
 * chat B and ask there). Each has its own spinner, Stop state, error, context
 * stats and approval prompt, so nothing of chat A ever shows on, or blocks,
 * chat B.
 */

import { useCallback, useState } from 'react';
import type { ChatError, ContextInfo, PendingToolApproval } from '../../../types';
import type { ChatRunSetters } from './useChatStream.types';

/** What the page knows about one chat's turn. */
interface ChatRun {
  /** A turn was asked for and has not ended. */
  loading: boolean;
  /** Its live event stream is open (or about to open). */
  streaming: boolean;
  /** Stop was clicked and the turn has not ended yet. */
  stopping: boolean;
  contextInfo: ContextInfo | null;
  error: ChatError | null;
  /** Tool-approval questions still to answer, oldest first; the first is shown. */
  approvals: PendingToolApproval[];
}

const IDLE_RUN: ChatRun = {
  loading: false,
  streaming: false,
  stopping: false,
  contextInfo: null,
  error: null,
  approvals: [],
};

/**
 * Key of the New Chat page's run: a first message whose chat has no id yet.
 * The colon keeps it apart from every real chat id.
 */
export const NEW_CHAT_RUN = ':new-chat';

type RunPatch = Partial<ChatRun> | ((run: ChatRun) => Partial<ChatRun>);

interface UseChatRunsReturn {
  /** The run of a chat (idle when nothing is known about it). */
  runOf: (key: string) => ChatRun;
  /** Merge a change into a chat's run. */
  patchRun: (key: string, patch: RunPatch) => void;
  /** Hand a run over to another key (the New Chat page's run gets its chat id). */
  moveRun: (from: string, to: string) => void;
  /** `useState`-shaped setters for one chat's run. */
  settersFor: (key: string) => ChatRunSetters;
}

/** Resolve a `useState`-style action against the current value. */
function resolve<T>(action: React.SetStateAction<T>, previous: T): T {
  return typeof action === 'function' ? (action as (prev: T) => T)(previous) : action;
}

/** Own the per-chat run states. */
export function useChatRuns(): UseChatRunsReturn {
  const [runs, setRuns] = useState<Record<string, ChatRun>>({});

  const runOf = useCallback((key: string) => runs[key] ?? IDLE_RUN, [runs]);

  const patchRun = useCallback((key: string, patch: RunPatch) => {
    setRuns((prev) => {
      const run = prev[key] ?? IDLE_RUN;
      return { ...prev, [key]: { ...run, ...(typeof patch === 'function' ? patch(run) : patch) } };
    });
  }, []);

  const moveRun = useCallback((from: string, to: string) => {
    setRuns((prev) => {
      const { [from]: moved, ...rest } = prev;
      return moved ? { ...rest, [to]: moved } : prev;
    });
  }, []);

  const settersFor = useCallback(
    (key: string): ChatRunSetters => ({
      setLoading: (action) =>
        patchRun(key, (run) => {
          const loading = resolve(action, run.loading);
          // The turn is over: Stop is armed again.
          return loading ? { loading } : { loading, stopping: false };
        }),
      setIsStreamingActive: (action) =>
        patchRun(key, (run) => ({ streaming: resolve(action, run.streaming) })),
      setContextInfo: (action) =>
        patchRun(key, (run) => ({ contextInfo: resolve(action, run.contextInfo) })),
      setError: (action) => patchRun(key, (run) => ({ error: resolve(action, run.error) })),
      setPendingApprovals: (action) =>
        patchRun(key, (run) => ({ approvals: resolve(action, run.approvals) })),
    }),
    [patchRun],
  );

  return { runOf, patchRun, moveRun, settersFor };
}
