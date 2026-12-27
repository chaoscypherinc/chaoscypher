// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Message normalization utility for the chat UI.
 *
 * Flattens nested `extra_metadata` fields from the API response into
 * top-level properties on each message, providing a consistent access
 * pattern for the rendering layer.
 */

import type { ChatMessage } from '../../../types';
import type { ExtendedChatMessage } from '../types';

/** The normalized form of each cached message, for as long as that exists. */
const normalizedByMessage = new WeakMap<ChatMessage, ExtendedChatMessage>();

/**
 * Normalize messages from API to flatten extra_metadata fields into top-level
 * properties for consistent access throughout the chat UI.
 *
 * Cached messages are never mutated, so the same message object always gives
 * the same normalized object. The bubbles rely on that: while one answer
 * streams, only its bubble renders again.
 */
export function normalizeMessages(messages: ChatMessage[]): ExtendedChatMessage[] {
  return messages.map(msg => {
    const known = normalizedByMessage.get(msg);
    if (known) return known;
    const normalized: ExtendedChatMessage = { ...msg };
    if (msg.extra_metadata) {
      // Flatten tool_calls from extra_metadata if not already present
      if (msg.extra_metadata.tool_calls && !normalized.tool_calls) {
        normalized.tool_calls = msg.extra_metadata.tool_calls;
      }
      // Flatten tool_call_id from extra_metadata if not already present
      if (msg.extra_metadata.tool_call_id && !normalized.tool_call_id) {
        normalized.tool_call_id = msg.extra_metadata.tool_call_id;
      }
      // Flatten name from extra_metadata if not already present
      if (msg.extra_metadata.name && !normalized.name) {
        normalized.name = msg.extra_metadata.name;
      }
      // Flatten thinking from extra_metadata if not already present
      if (msg.extra_metadata.thinking && !normalized.thinking) {
        normalized.thinking = msg.extra_metadata.thinking;
      }
      // Flatten referenced_entities from extra_metadata
      if (msg.extra_metadata.referenced_entities) {
        normalized.referenced_entities = msg.extra_metadata.referenced_entities;
      } else if (msg.extra_metadata.entity_references) {
        // Legacy key from the queued worker (2026-06-09..10) — existing rows only
        normalized.referenced_entities = msg.extra_metadata.entity_references;
      }
      // Flatten chunk_citations from extra_metadata
      if (msg.extra_metadata.chunk_citations) {
        normalized.chunk_citations = msg.extra_metadata.chunk_citations;
      }
      // Flatten cached_tool_calls from extra_metadata
      if (msg.extra_metadata.cached_tool_calls) {
        normalized.cached_tool_calls = msg.extra_metadata.cached_tool_calls;
      }
      // Flatten llm_debug from extra_metadata
      if (msg.extra_metadata.llm_debug) {
        normalized.llm_debug = msg.extra_metadata.llm_debug;
      }
      // Flatten validation from extra_metadata
      if (msg.extra_metadata.validation) {
        normalized.validation = msg.extra_metadata.validation;
      }
      // Flatten truncation/stream warnings from extra_metadata
      if (msg.extra_metadata.warnings) {
        normalized.warnings = msg.extra_metadata.warnings;
      }
      // Merge per_citation verdicts into chunk citations for persisted
      // messages. Rebuild the map immutably: `normalized.chunk_citations` is
      // the SAME object as `msg.extra_metadata.chunk_citations` held in the
      // TanStack Query cache, and cache data must never be mutated in place
      // (CLAUDE.md § State management: clone, never mutate).
      const perCitation = msg.extra_metadata.validation?.per_citation;
      if (perCitation && normalized.chunk_citations) {
        normalized.chunk_citations = Object.fromEntries(
          Object.entries(normalized.chunk_citations).map(([id, cite]) => {
            const v = (perCitation as Record<string, { verdict: string }>)[id]?.verdict;
            return [
              id,
              {
                ...cite,
                validation_verdict:
                  v === 'correct' ? ('correct' as const) : v === 'wrong' ? ('wrong' as const) : null,
              },
            ];
          }),
        );
      }
    }
    normalizedByMessage.set(msg, normalized);
    return normalized;
  });
}
