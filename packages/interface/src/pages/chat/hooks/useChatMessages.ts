// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Chat message state and send orchestration hook.
 *
 * Post-rearchitecture (2026-05-25): the current chat + its history live in the
 * `['chat', id]` query cache (read via `useChat`, written via the
 * `cacheWriter`); this hook no longer owns `currentChat`/`messages` `useState`
 * and no longer exposes `setMessages`/`setCurrentChat`. It still owns the
 * editor state (input, pendingScope) and the send/scope orchestration that
 * drives `useChatStream`. The state of a running turn (loading, error,
 * isStreamingActive, contextInfo, pendingApproval) is kept per chat in
 * `useChatRuns`; this hook shows the one of the chat on screen.
 */

import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { useParams, useNavigate, useLocation } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { chatApi } from '../../../services/api/chat';
import {
  useChat as useChatQuery,
  useCreateChat,
  useUpdateScope,
  useClearScope,
  makeChatCacheWriter,
} from '../../../services/api/useChats';
import type {
  Chat,
  ChatError,
  ContextInfo,
  PendingToolApproval,
} from '../../../types';
import { logger } from '../../../utils/logger';
import type { ExtendedChatMessage } from '../types';
import { getApiErrorMessage, isAbortError } from '../../../utils/errors';
import { normalizeMessages } from './normalizeMessages';
import { NEW_CHAT_RUN, useChatRuns } from './useChatRuns';
import { useChatStream } from './useChatStream';

/** The bubble that waits for an answer. */
const ANSWER_PLACEHOLDER = { role: 'assistant' as const, content: '', thinking: '...' };

/** Error codes of a turn that is stored but was not queued (see POST /send). */
const NOT_QUEUED_CODES = new Set(['CHAT_NOT_QUEUED', 'QUEUE_FULL']);

/** Whether the server kept the question but could not start its answer. */
function wasStoredButNotQueued(err: unknown): boolean {
  const body = (err as { response?: { data?: { error?: string } } } | null)?.response?.data;
  return NOT_QUEUED_CODES.has(body?.error ?? '');
}

/** The HTTP status of a failed request, if it got an answer. */
function statusOf(err: unknown): unknown {
  return err && typeof err === 'object' && 'status' in err ? err.status : null;
}

/** The server holds the question: Retry runs the turn again. */
function turnFailed(err: unknown, fallback: string): ChatError {
  return {
    message: getApiErrorMessage(err) || fallback,
    code: 'TURN_FAILED',
    details: { is_retryable: true, suggested_action: 'Click Retry to run this turn again.' },
  };
}

/** The request never took effect, so there is no turn to run again. */
function requestFailed(err: unknown, fallback: string, isRetryable: boolean): ChatError {
  return {
    message: getApiErrorMessage(err) || fallback,
    code: 'NETWORK_ERROR',
    details: {
      is_retryable: isRetryable,
      suggested_action: 'Check your network connection and try again.',
    },
  };
}

/**
 * Return type for the useChatMessages hook.
 */
interface UseChatMessagesReturn {
  /** Currently loaded chat (full data), from the `['chat', id]` cache */
  currentChat: Chat | null;
  /** Normalized messages for the current chat */
  messages: ExtendedChatMessage[];
  /** Current text input value */
  input: string;
  /** Update the text input value */
  setInput: (value: string) => void;
  /** Whether a message is being sent/streamed */
  loading: boolean;
  /** Current error state */
  error: ChatError | null;
  /** Set error (for retry action) */
  setError: (error: ChatError | null) => void;
  /** Clear the current error */
  clearError: () => void;
  /** Whether SSE streaming is actively receiving events */
  isStreamingActive: boolean;
  /** Context window usage information from the backend */
  contextInfo: ContextInfo | null;
  /** Ref for the messages scroll anchor */
  messagesEndRef: React.RefObject<HTMLDivElement | null>;
  /** Ref for the text input element */
  inputRef: React.RefObject<HTMLInputElement | null>;
  /** Send a message (or a quick action message) */
  handleSend: (quickActionMessage?: string) => Promise<void>;
  /**
   * Request cancellation of the in-flight turn. The worker stops at the
   * next step boundary; the `done {status: "cancelled"}` event (not this
   * call) is what ends the spinner, so the partial answer stays truthful.
   */
  handleStop: () => Promise<void>;
  /**
   * Re-run the last turn after a worker failure WITHOUT re-posting the
   * user message (it is already persisted; re-sending would duplicate it).
   */
  handleRetry: () => Promise<void>;
  /** Drop the last answer and re-run the turn (Regenerate button). */
  handleRegenerate: () => Promise<void>;
  /** Arm edit-and-resend for a persisted user message (populates the input). */
  startEditMessage: (messageId: string, content: string) => void;
  /** True between a Stop click and the turn actually ending (button guard). */
  stopping: boolean;
  /** Update the source scope of the current chat */
  handleUpdateScope: (sourceIds: string[]) => Promise<void>;
  /** Clear the source scope of the current chat */
  handleClearScope: () => Promise<void>;
  /** Pending source scope for new chat (before first message) */
  pendingScope: string[];
  /** Set pending scope for the next new chat */
  setPendingScope: (sourceIds: string[]) => void;
  /** The oldest unanswered tool-approval question of the chat, if any. */
  pendingApproval: PendingToolApproval | null;
  /**
   * Send the user's approve/reject decision to the backend. Resolves once
   * the backend acknowledges (or throws on HTTP failure). On success the
   * question goes and the next one, if any, takes its place.
   */
  decideToolApproval: (decision: 'approve' | 'reject') => Promise<void>;
}

/**
 * Manages message state, send orchestration, and scope for the current chat.
 *
 * Reads the current chat from the `['chat', id]` query cache, drives the SSE
 * stream (which writes partials into that same cache), and owns auto-scroll,
 * input focus, URL-based chat loading, and initial-message auto-send from the
 * omnibar.
 */
export function useChatMessages(): UseChatMessagesReturn {
  const { chatId: urlChatId } = useParams<{ chatId?: string }>();
  const navigate = useNavigate();
  const routerLocation = useLocation();
  const queryClient = useQueryClient();

  // ---------------------------------------------------------------------------
  // Cache-backed current chat + messages
  // ---------------------------------------------------------------------------

  const { data: chatData } = useChatQuery(urlChatId);
  const currentChat = chatData ?? null;
  const messages = useMemo(
    () => normalizeMessages(currentChat?.messages || []),
    [currentChat?.messages],
  );

  const cacheWriter = useMemo(() => makeChatCacheWriter(queryClient), [queryClient]);
  const createChat = useCreateChat();
  const updateScope = useUpdateScope();
  const clearScope = useClearScope();

  // ---------------------------------------------------------------------------
  // Stream-control / editor state (genuine UI state — stays useState)
  // ---------------------------------------------------------------------------

  const { runOf, patchRun, moveRun, settersFor } = useChatRuns();
  /** The run on screen: the open chat's, or the New Chat page's own. */
  const shownRunKey = currentChat?.id ?? urlChatId ?? NEW_CHAT_RUN;
  const {
    loading,
    streaming: isStreamingActive,
    stopping,
    contextInfo,
    error,
    approvals,
  } = runOf(shownRunKey);
  const pendingApproval = approvals[0] ?? null;

  const [input, setInput] = useState('');
  const [pendingScope, setPendingScope] = useState<string[]>([]);
  /** When set, the next send REPLACES this user message (edit-and-resend). */
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null);
  const initialMessageHandledRef = useRef(false);
  /** Whether the New Chat page is on screen now, for a chat that is being created. */
  const onNewChatPageRef = useRef(!urlChatId);
  useEffect(() => {
    onNewChatPageRef.current = !urlChatId;
    return () => {
      onNewChatPageRef.current = false;
    };
  }, [urlChatId]);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  // ---------------------------------------------------------------------------
  // Stream Hook
  // ---------------------------------------------------------------------------

  const { streamEvents, markStreamActivity } = useChatStream(
    { cacheWriter, settersFor },
    currentChat,
    isStreamingActive,
  );

  /** Mark a chat's turn as asked for: spinner on, last error gone. */
  const beginRun = useCallback(
    (key: string) => {
      patchRun(key, { loading: true, streaming: true, stopping: false, error: null });
      markStreamActivity(key);
    },
    [patchRun, markStreamActivity],
  );

  /** End a chat's turn on the page, with an error when there is one. */
  const endRun = useCallback(
    (key: string, error?: ChatError) => {
      patchRun(key, {
        loading: false,
        streaming: false,
        stopping: false,
        ...(error ? { error } : {}),
      });
    },
    [patchRun],
  );

  // ---------------------------------------------------------------------------
  // Focus Effects (scroll-follow lives in ChatMessageList, which owns the
  // scroll container and knows whether the reader is near the bottom)
  // ---------------------------------------------------------------------------

  // Auto-focus input on mount and when chat changes
  useEffect(() => {
    const timer = setTimeout(() => inputRef.current?.focus(), 50);
    return () => clearTimeout(timer);
  }, [urlChatId]);

  // An error of the New Chat page (its chat could not be created) is about a
  // message that is gone once the reader moves on.
  useEffect(() => {
    if (urlChatId) patchRun(NEW_CHAT_RUN, { error: null });
  }, [urlChatId, patchRun]);

  // Restore focus when loading completes (after streaming finishes)
  useEffect(() => {
    if (!loading && !isStreamingActive) {
      const timer = setTimeout(() => inputRef.current?.focus(), 50);
      return () => clearTimeout(timer);
    }
  }, [loading, isStreamingActive]);

  // ---------------------------------------------------------------------------
  // Refresh-resilience
  // ---------------------------------------------------------------------------

  /** Guards the reattach effect against re-subscribing the same chat. */
  const resubscribedForRef = useRef<string | null>(null);

  // A loaded chat that is still processing in the background gets its live
  // stream (and spinner) reattached — covers page refresh mid-turn AND
  // switching back to a processing chat. Without this the page is blind
  // until the slow poll catches up (2026-06-10 audit).
  useEffect(() => {
    const id = currentChat?.id;
    if (!id || currentChat?.status !== 'processing') return;
    if (resubscribedForRef.current === id || isStreamingActive) return;
    resubscribedForRef.current = id;
    beginRun(id);
    void streamEvents(id, false).catch((err) => {
      if (isAbortError(err)) return;
      logger.error('Failed to reattach chat stream:', err);
      endRun(id);
    });
  }, [currentChat?.id, currentChat?.status, isStreamingActive, streamEvents, beginRun, endRun]);

  // Re-arm the reattach guard when leaving the chat so revisiting works.
  useEffect(() => {
    if (resubscribedForRef.current && resubscribedForRef.current !== urlChatId) {
      resubscribedForRef.current = null;
    }
  }, [urlChatId]);

  // ---------------------------------------------------------------------------
  // Send Message (SSE Streaming)
  // ---------------------------------------------------------------------------

  const handleSend = useCallback(async (quickActionMessage?: string) => {
    const messageToSend = quickActionMessage || input;

    if (!messageToSend.trim()) return;
    // The chat in the address is still loading (or cannot be loaded): keep the
    // text, and do not put it into a new chat.
    if (urlChatId && !currentChat) return;
    // The run belongs to the New Chat page until the new chat has an id. Only
    // this chat's own turn blocks a send; other chats may be answering.
    let runKey = currentChat?.id ?? NEW_CHAT_RUN;
    if (runOf(runKey).loading) return;

    // Clear input only if it's not a quick action
    if (!quickActionMessage) {
      setInput('');
    }
    beginRun(runKey);

    // Edit-and-resend: the armed message (and everything after it) is
    // replaced server-side; mirror that in the optimistic cache write.
    const replaceFromId = quickActionMessage ? null : editingMessageId;
    if (replaceFromId) setEditingMessageId(null);

    /** Write the optimistic user message + assistant placeholder into the
     * `['chat', id]` cache (immutably), honoring an armed edit. */
    const appendOptimistic = (chatId: string) => {
      cacheWriter.updateMessages(chatId, (prev) => {
        let kept = prev;
        if (replaceFromId) {
          const anchorIdx = prev.findIndex((m) => (m as { id?: string }).id === replaceFromId);
          if (anchorIdx >= 0) kept = prev.slice(0, anchorIdx);
        }
        return [
          ...kept,
          { role: 'user', content: messageToSend },
          ANSWER_PLACEHOLDER,
        ];
      });
    };

    let created = false;
    let accepted = false;
    try {
      // Create a new chat if one doesn't exist. `useCreateChat` seeds the
      // `['chat', newId]` cache + invalidates the list; we then navigate and
      // write the optimistic messages into the freshly-seeded cache entry so
      // the in-flight stream has somewhere to land.
      let chatId: string | undefined = currentChat?.id;
      let wasNewChat = false;
      if (!chatId) {
        const createOptions = pendingScope.length > 0 ? { source_ids: pendingScope } : {};
        const newChat = await createChat.mutateAsync(createOptions);
        chatId = newChat.id;
        wasNewChat = true;
        created = true;
        moveRun(NEW_CHAT_RUN, chatId);
        markStreamActivity(chatId);
        runKey = chatId;
        setPendingScope([]);
        // The reader may have opened another chat meanwhile: leave them there.
        if (onNewChatPageRef.current) navigate(`/chat/${chatId}`);
        appendOptimistic(chatId);
      } else {
        appendOptimistic(chatId);
      }

      // Submit message for background processing
      await chatApi.send(chatId, messageToSend, replaceFromId ?? undefined);
      accepted = true;

      // Subscribe to live events via SSE
      await streamEvents(chatId, wasNewChat);
    } catch (err) {
      // Ignore abort errors (caused by component unmount or new stream replacing old one)
      if (isAbortError(err)) return;
      logger.error('Chat error:', err);
      if (!currentChat && !created && !onNewChatPageRef.current) {
        // The reader left before the new chat failed; the message is gone, so
        // the error would stand on the New Chat page about nothing.
        endRun(runKey);
        return;
      }
      // Once the server holds the message, sending it again would store it
      // twice; the turn is run again instead.
      endRun(
        runKey,
        accepted || wasStoredButNotQueued(err)
          ? turnFailed(err, 'Failed to send message')
          : requestFailed(err, 'Failed to send message', true),
      );
    }
  }, [input, runOf, beginRun, endRun, moveRun, markStreamActivity, currentChat, urlChatId, pendingScope, editingMessageId, navigate, createChat, cacheWriter, streamEvents]);

  // ---------------------------------------------------------------------------
  // Stop / cancel the in-flight turn
  // ---------------------------------------------------------------------------

  /**
   * POST /chats/{id}/cancel. Does NOT optimistically flip `loading` — the
   * worker's `done {status: "cancelled"}` event is the single source of
   * truth for the turn ending (it carries the persisted partial answer).
   * 404/409 mean the turn already finished; treat as a no-op.
   */
  const handleStop = useCallback(async () => {
    const chatId = currentChat?.id;
    if (!chatId || !loading || stopping) return;
    patchRun(chatId, { stopping: true });
    try {
      await chatApi.cancel(chatId);
    } catch (err) {
      const status = statusOf(err);
      if (status === 404 || status === 409) {
        return; // turn already over — the done/error event will land shortly
      }
      logger.error('Failed to cancel chat turn:', err);
      patchRun(chatId, { stopping: false }); // genuine failure: let the user try again
    }
  }, [currentChat, loading, stopping, patchRun]);

  // ---------------------------------------------------------------------------
  // Retry a failed turn / regenerate the last answer
  // ---------------------------------------------------------------------------

  /**
   * Run the shown chat's last question again: POST /retry (the turn failed,
   * its question is stored) or POST /regenerate (drop the answer it has),
   * then attach to the stream. Everything after the question gives way to the
   * placeholder, as it does in the backend, and comes back when the request
   * is refused.
   */
  const rerunLastTurn = useCallback(async (request: 'retry' | 'regenerate') => {
    const chatId = currentChat?.id;
    if (!chatId || loading) return;
    beginRun(chatId);
    let before: Chat['messages'] = [];
    cacheWriter.updateMessages(chatId, (prev) => {
      before = prev;
      const lastUserIdx = prev.map((m) => m.role).lastIndexOf('user');
      const kept = lastUserIdx >= 0 ? prev.slice(0, lastUserIdx + 1) : prev;
      return [...kept, ANSWER_PLACEHOLDER];
    });
    let accepted = false;
    try {
      await chatApi[request](chatId);
      accepted = true;
      await streamEvents(chatId, false);
    } catch (err) {
      if (isAbortError(err)) return;
      logger.error(`Chat ${request} error:`, err);
      const turnStored = accepted || wasStoredButNotQueued(err);
      if (!turnStored) {
        cacheWriter.updateMessages(chatId, () => before);
        // Nobody here knows what the server did (a lost answer may hide a
        // turn it started; a 409 says the page is behind): show what it has.
        cacheWriter.invalidateChat(chatId);
      }
      const fallback = `Failed to ${request}`;
      endRun(
        chatId,
        // A refused Regenerate left the old answer in place: the way to ask
        // again is Regenerate, not Retry.
        turnStored || request === 'retry'
          ? turnFailed(err, fallback)
          : requestFailed(err, fallback, false),
      );
    }
  }, [currentChat, loading, beginRun, endRun, cacheWriter, streamEvents]);

  /**
   * Used by the error panel's Retry button for worker/stream failures. A
   * failed retry surfaces as a fresh error.
   */
  const handleRetry = useCallback(() => rerunLastTurn('retry'), [rerunLastTurn]);

  /** Drop the last answer and ask for a new one. */
  const handleRegenerate = useCallback(() => rerunLastTurn('regenerate'), [rerunLastTurn]);

  // ---------------------------------------------------------------------------
  // Edit-and-resend
  // ---------------------------------------------------------------------------

  /** Populate the input with a persisted user message and arm replacement. */
  const startEditMessage = useCallback((messageId: string, content: string) => {
    setEditingMessageId(messageId);
    setInput(content);
    inputRef.current?.focus();
  }, []);

  // Clearing the input (or switching chats) disarms a pending edit so a
  // fresh question can never silently replace an old message.
  const setInputAndMaybeDisarm = useCallback((value: string) => {
    setInput(value);
    if (value === '') setEditingMessageId(null);
  }, []);

  useEffect(() => {
    setEditingMessageId(null);
  }, [urlChatId]);

  // ---------------------------------------------------------------------------
  // Auto-send initial message from omnibar (passed via router state)
  // ---------------------------------------------------------------------------

  useEffect(() => {
    const initialMessage = (routerLocation.state as { initialMessage?: string } | null)?.initialMessage;
    if (initialMessage && !initialMessageHandledRef.current) {
      initialMessageHandledRef.current = true;
      // Clear the state so a browser back/forward doesn't re-trigger
      navigate(routerLocation.pathname, { replace: true, state: {} });
      // Small delay to ensure component is fully mounted
      const timer = setTimeout(() => handleSend(initialMessage), 50);
      return () => clearTimeout(timer);
    }
  }, [routerLocation.state, routerLocation.pathname, navigate, handleSend]);

  // ---------------------------------------------------------------------------
  // Scope Management
  // ---------------------------------------------------------------------------

  const handleUpdateScope = useCallback(async (sourceIds: string[]) => {
    if (!currentChat?.id) return;
    try {
      await updateScope.mutateAsync({ chatId: currentChat.id, sourceIds });
    } catch (err) {
      logger.error('Failed to update scope:', err);
    }
  }, [currentChat, updateScope]);

  const handleClearScope = useCallback(async () => {
    if (!currentChat?.id) return;
    try {
      await clearScope.mutateAsync(currentChat.id);
    } catch (err) {
      logger.error('Failed to clear scope:', err);
    }
  }, [currentChat, clearScope]);

  const setError = useCallback(
    (next: ChatError | null) => patchRun(shownRunKey, { error: next }),
    [patchRun, shownRunKey],
  );

  const clearError = useCallback(() => setError(null), [setError]);

  // ---------------------------------------------------------------------------
  // Tool Approval
  // ---------------------------------------------------------------------------

  /**
   * POST the user's approve/reject decision to the backend. On success,
   * the server-side stream resumes and sends either `tool_calls` +
   * `tool_result` (approve path) or `tool_rejected` (reject path).
   *
   * A 404 means the tool call is no longer pending (already decided or
   * the stream ended). We swallow the 404 and clear local state — the UI
   * was stale.
   */
  const decideToolApproval = useCallback(
    async (decision: 'approve' | 'reject') => {
      // Only the on-screen chat's prompt is ever shown, so only it is decided;
      // post for the chat whose stream raised it (the backend keys by chat).
      const approval = pendingApproval;
      if (!approval) return;
      // Only the answered question goes: the next one may have arrived
      // while the request was on its way.
      const clearAnswered = () =>
        settersFor(approval.chat_id).setPendingApprovals((prev) =>
          prev.filter((one) => one.approval_id !== approval.approval_id),
        );
      try {
        await chatApi.decideTool(approval.chat_id, approval.approval_id, decision);
        clearAnswered();
      } catch (err) {
        // 404 → tool call is no longer pending (race with timeout or
        // stream ending). Clear local state so the user isn't stuck.
        if (statusOf(err) === 404) {
          logger.warn('tool_decision 404 — tool call no longer pending, clearing');
          clearAnswered();
          return;
        }
        logger.error('Failed to submit tool decision:', err);
        throw err;
      }
    },
    [pendingApproval, settersFor],
  );

  return {
    currentChat,
    messages,
    input,
    setInput: setInputAndMaybeDisarm,
    loading,
    error,
    setError,
    clearError,
    isStreamingActive,
    contextInfo,
    messagesEndRef,
    inputRef,
    handleSend,
    handleStop,
    handleRetry,
    handleRegenerate,
    startEditMessage,
    stopping,
    handleUpdateScope,
    handleClearScope,
    pendingScope,
    setPendingScope,
    pendingApproval,
    decideToolApproval,
  };
}
