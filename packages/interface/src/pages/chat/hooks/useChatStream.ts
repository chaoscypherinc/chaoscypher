// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * SSE streaming and polling fallback hook for chat messages.
 *
 * Manages the connection lifecycle for real-time event streams from the
 * backend worker. Event parsing is delegated to `handleStreamEvent`.
 * Falls back to periodic polling when SSE is unavailable.
 *
 * Post-rearchitecture (2026-05-25): the streamed conversation is written into
 * the `['chat', id]` query cache via the injected `cacheWriter` rather than
 * into passed-in `setMessages`/`setChats` setters. The cache is the single
 * source of truth; this hook only owns connection lifecycle + stream-control
 * flags.
 */

import { useCallback, useEffect, useRef } from 'react';
import { useAppConfig } from '../../../contexts/useAppConfig';
import { chatApi } from '../../../services/api/chat';
import type { Chat } from '../../../types';
import { normalizeMessages } from './normalizeMessages';
import { logger } from '../../../utils/logger';
import { createAccumulator, handleStreamEvent } from './handleStreamEvent';
import { createStreamTextBatcher } from './streamTextBatcher';
import type { StreamCallbacks, UseChatStreamReturn } from './useChatStream.types';

/** How many chats may keep a live stream open at once. */
const MAX_OPEN_STREAMS = 3;

/**
 * Manages SSE streaming and polling fallback for real-time chat messages.
 *
 * The `streamEvents` function opens an SSE connection, reads chunks from
 * the response body, and delegates each parsed event to `handleStreamEvent`.
 * Polling runs as a degraded-mode fallback on a 5-second interval.
 *
 * Each chat has its own stream, so several turns can run side by side.
 *
 * @param callbacks   cache writer + per-chat stream-control setters
 * @param currentChat the chat currently loaded (drives polling), or null
 * @param isStreamingActive whether SSE is delivering events for `currentChat`
 */
export function useChatStream(
  callbacks: StreamCallbacks,
  currentChat: Chat | null,
  isStreamingActive: boolean,
): UseChatStreamReturn {
  const config = useAppConfig();
  const chatPollMs = config.intervals_chat_poll_ms;
  const sseRecentEventWindowMs = config.intervals_sse_recent_event_window_ms;
  const pollingIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
  /** When each chat's stream last said something. */
  const lastEventAtRef = useRef<Record<string, number>>({});
  /** The open streams by chat, oldest first. */
  const openStreamsRef = useRef(new Map<string, AbortController>());

  // Refs for values read inside the polling interval — avoids recreating
  // the interval every time the chat object or streaming flag changes.
  const currentChatRef = useRef(currentChat);
  const isStreamingActiveRef = useRef(isStreamingActive);
  useEffect(() => {
    currentChatRef.current = currentChat;
  }, [currentChat]);
  useEffect(() => {
    isStreamingActiveRef.current = isStreamingActive;
  }, [isStreamingActive]);

  const { cacheWriter, settersFor } = callbacks;

  // ---------------------------------------------------------------------------
  // Polling
  // ---------------------------------------------------------------------------

  const stopPolling = useCallback(() => {
    if (pollingIntervalRef.current) {
      clearInterval(pollingIntervalRef.current);
      pollingIntervalRef.current = null;
    }
  }, []);

  const startPolling = useCallback(() => {
    if (pollingIntervalRef.current || !currentChatRef.current) return;

    // Don't poll if tab is hidden
    if (document.hidden) return;

    pollingIntervalRef.current = setInterval(async () => {
      try {
        // Skip polling if we're actively streaming via SSE
        if (isStreamingActiveRef.current) return;

        // Also skip if we received a stream event recently (within the
        // operator-tunable SSE recency window).
        const chat = currentChatRef.current;
        if (!chat) return;
        const timeSinceLastEvent = Date.now() - (lastEventAtRef.current[chat.id] ?? 0);
        if (timeSinceLastEvent < sseRecentEventWindowMs) return;

        const updated = await chatApi.getChat(chat.id);

        // Write the freshly-fetched chat (history + status) into the cache,
        // re-normalizing messages so the render layer sees flattened fields.
        cacheWriter.updateMessages(updated.id, () => normalizeMessages(updated.messages || []));
        cacheWriter.patchChat(updated.id, {
          status: updated.status,
          message_count: updated.message_count,
          title: updated.title,
          source_ids: updated.source_ids,
          updated_at: updated.updated_at,
        });
        cacheWriter.patchListEntry(updated.id, {
          status: updated.status,
          message_count: updated.message_count,
        });

        if (updated.status !== 'processing') {
          stopPolling();
          settersFor(updated.id).setLoading(false);
        }
      } catch (err) {
        logger.error('Polling error:', err);
      }
    }, chatPollMs);
  }, [stopPolling, cacheWriter, settersFor, chatPollMs, sseRecentEventWindowMs]);

  // Start polling when chat is processing; pause when tab is hidden.
  useEffect(() => {
    if (currentChat?.status === 'processing') {
      startPolling();
    } else {
      stopPolling();
    }

    const handleVisibilityChange = () => {
      if (document.hidden) {
        stopPolling();
      } else if (currentChat?.status === 'processing') {
        startPolling();
      }
    };

    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      stopPolling();
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, [currentChat?.status, currentChat?.id, startPolling, stopPolling]);

  // Abort every open stream on unmount
  useEffect(() => {
    const open = openStreamsRef.current;
    return () => {
      open.forEach((controller) => controller.abort());
    };
  }, []);

  // ---------------------------------------------------------------------------
  // SSE Event Stream
  // ---------------------------------------------------------------------------

  /** Read one chat's event stream to its end, writing into that chat only. */
  const readStream = useCallback(async (chatId: string, wasNewChat: boolean, signal: AbortSignal) => {
    const setters = settersFor(chatId);
    const eventsUrl = chatApi.getEventsUrl(chatId);
    const response = await fetch(eventsUrl, {
      signal,
      credentials: 'include',
    });

    // The page moved on (unmounted, or this chat has a newer stream): this one
    // must not touch the chat's state again.
    if (signal.aborted) return;

    if (!response.ok) {
      logger.warn('Events SSE failed, falling back to polling');
      // Clear stream-control flags BEFORE starting polling. Otherwise `loading`
      // keeps the input permanently disabled AND the poll guard
      // (`if (isStreamingActiveRef.current) return`) neuters the fallback —
      // stranding the user on an infinite spinner with no in-app recovery.
      setters.setLoading(false);
      setters.setIsStreamingActive(false);
      // The poller follows the chat on screen; opening another chat that is
      // still processing attaches to its stream again.
      if (currentChatRef.current?.id === chatId) startPolling();
      return;
    }

    const reader = response.body?.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    const acc = createAccumulator();

    // Bind the message updater to this chat's cache entry. `handleStreamEvent`
    // calls `setMessages((prev) => next)`; we route that updater through the
    // immutable cache writer.
    const dispatchers = {
      setMessages: (updater: (prev: Chat['messages']) => Chat['messages']) =>
        cacheWriter.updateMessages(chatId, updater),
      ...setters,
    };

    const doneCallbacks = {
      onDone: async (dChatId: string, dWasNewChat: boolean, hadContent: boolean) => {
        // Auto-generate title for newly created chats, then patch the list +
        // the cached chat object.
        if (dWasNewChat && dChatId) {
          chatApi.generateTitle(dChatId).then((updated) => {
            if (updated?.title && updated.title !== 'New Chat') {
              cacheWriter.patchListEntry(dChatId, { title: updated.title });
              cacheWriter.patchChat(dChatId, { title: updated.title });
            }
          }).catch(() => {
            // Silently ignore title generation failures
          });
        }

        // The turn is over: patch the cached status directly so the
        // processing-keyed poller stops immediately instead of limping on
        // until a refetch resolves (2026-06-10 audit).
        cacheWriter.patchChat(dChatId, { status: 'active' });
        cacheWriter.patchListEntry(dChatId, { status: 'active' });

        // Contentless done = we subscribed after the worker finished. The
        // status patch above just stopped the processing-keyed poller, and
        // the detail query never refetches on its own (staleTime: Infinity),
        // so refetch it explicitly or the persisted answer never renders
        // (2026-07-27 audit).
        if (!hadContent) {
          cacheWriter.invalidateChat(dChatId);
        }

        // Refresh the sidebar list (status / message_count / new chat).
        cacheWriter.invalidateList();
      },
    };

    const text = createStreamTextBatcher((data) => {
      if (signal.aborted) return;
      const ts = handleStreamEvent(data, acc, dispatchers, chatId, wasNewChat, doneCallbacks);
      if (ts > 0) lastEventAtRef.current[chatId] = ts;
    });
    // A cancelled stream must not write again, not even its waiting text.
    signal.addEventListener('abort', text.discard);

    if (reader) {
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;

          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split('\n');
          buffer = lines.pop() || '';

          for (const line of lines) {
            if (!line.trim() || line.startsWith(':')) continue;

            if (line.startsWith('data: ')) {
              const dataStr = line.substring(6).trim();
              if (!dataStr) continue;

              try {
                text.push(JSON.parse(dataStr));
              } catch (parseErr) {
                logger.error('Failed to parse SSE event:', parseErr);
              }
            }
          }
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') {
          return; // Expected: stream was cancelled
        }
        text.flush();
        throw err;
      }
    }
    text.flush();

    // Ensure loading is cleared after stream completes
    if (!acc.isDone && !signal.aborted) {
      setters.setLoading(false);
      setters.setIsStreamingActive(false);
      cacheWriter.invalidateList();
    }
  }, [startPolling, cacheWriter, settersFor]);

  /**
   * Open a chat's stream beside those of other chats. A browser allows a page
   * about six connections to one server, and each stream holds one, so past
   * MAX_OPEN_STREAMS the oldest one that is not on screen is closed. Its turn
   * goes on in the worker; opening that chat attaches to it again.
   */
  const streamEvents = useCallback(async (chatId: string, wasNewChat: boolean) => {
    const open = openStreamsRef.current;
    open.get(chatId)?.abort();
    open.delete(chatId);
    const surplus = [...open.keys()]
      .filter((id) => id !== currentChatRef.current?.id)
      .slice(0, Math.max(0, open.size - (MAX_OPEN_STREAMS - 1)));
    for (const id of surplus) {
      open.get(id)?.abort();
      open.delete(id);
      cacheWriter.patchChat(id, { status: 'processing' });
      const setters = settersFor(id);
      setters.setLoading(false);
      setters.setIsStreamingActive(false);
    }

    const controller = new AbortController();
    open.set(chatId, controller);
    try {
      await readStream(chatId, wasNewChat, controller.signal);
    } finally {
      if (open.get(chatId) === controller) open.delete(chatId);
    }
  }, [readStream, cacheWriter, settersFor]);

  const markStreamActivity = useCallback((chatId: string) => {
    lastEventAtRef.current[chatId] = Date.now();
  }, []);

  return { streamEvents, markStreamActivity };
}
