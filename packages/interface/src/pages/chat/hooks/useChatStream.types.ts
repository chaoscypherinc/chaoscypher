// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Type definitions for the chat stream hook.
 *
 * Separated to avoid circular imports between `useChatStream` and
 * `useChatMessages`, which both reference these interfaces.
 */

import type { ChatError, ContextInfo, PendingToolApproval } from '../../../types';
import type { ChatCacheWriter } from '../../../services/api/useChats';

/** Setters for the state of ONE chat's running turn (see `useChatRuns`). */
export interface ChatRunSetters {
  setLoading: React.Dispatch<React.SetStateAction<boolean>>;
  setIsStreamingActive: React.Dispatch<React.SetStateAction<boolean>>;
  setContextInfo: React.Dispatch<React.SetStateAction<ContextInfo | null>>;
  setError: React.Dispatch<React.SetStateAction<ChatError | null>>;
  /**
   * The tool-approval questions still to answer, oldest first. The UI shows
   * the first one; the backend stream is blocked server-side until
   * `POST /chats/{id}/tool_decision` resolves it. The next question can
   * arrive before that request returns, so a question leaves only by its id.
   */
  setPendingApprovals: React.Dispatch<React.SetStateAction<PendingToolApproval[]>>;
}

/**
 * Inputs the stream hook needs to write streamed events.
 *
 * Post-rearchitecture (2026-05-25) the streamed conversation lives in the
 * `['chat', id]` query cache, written via `cacheWriter`, NOT in passed-in
 * `setMessages`/`setChats`/`setCurrentChat` setters. The turn's own state
 * (spinner, error, approval, ...) is written per chat.
 */
export interface StreamCallbacks {
  /** Immutable writers into the chat / list query cache. */
  cacheWriter: ChatCacheWriter;
  /** Setters bound to the run of the given chat. Must be stable. */
  settersFor: (chatId: string) => ChatRunSetters;
}

/**
 * Return type for the useChatStream hook.
 */
export interface UseChatStreamReturn {
  /**
   * Subscribe to a chat's SSE events and process them into the cache. Other
   * chats' streams stay open; an older stream of the same chat is replaced.
   */
  streamEvents: (chatId: string, wasNewChat: boolean) => Promise<void>;
  /** Note that a chat's turn has just started, so the poller holds off. */
  markStreamActivity: (chatId: string) => void;
}
