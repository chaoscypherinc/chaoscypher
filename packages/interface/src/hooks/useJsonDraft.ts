// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useState } from 'react';

interface UseJsonDraftOptions<T> {
  value: T;
  onChange: (value: T) => void;
  /** Why a parsed value will not do ("Enter a JSON object"), or null. */
  check: (parsed: unknown) => string | null;
}

export interface JsonDraft {
  text: string;
  /** Why the text cannot be saved yet, or null. */
  error: string | null;
  setText: (text: string) => void;
  /** Leave the field: text that was read is let go, text that was not is kept. */
  leave: () => void;
  /** Drop the text, read or not. */
  discard: () => void;
}

/**
 * A JSON text field typed by hand: the text stays as typed, and each text that
 * reads as JSON goes to `onChange`. While `error` is set the text on screen is
 * not the value, so the editor must not save.
 */
export function useJsonDraft<T>({ value, onChange, check }: UseJsonDraftOptions<T>): JsonDraft {
  const [draft, setDraft] = useState<{ text: string; error: string | null } | null>(null);

  const setText = (text: string) => {
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      setDraft({ text, error: 'This is not valid JSON yet' });
      return;
    }
    const error = check(parsed);
    setDraft({ text, error });
    if (!error) onChange(parsed as T);
  };

  return {
    text: draft?.text ?? JSON.stringify(value, null, 2),
    error: draft?.error ?? null,
    setText,
    leave: () => setDraft((current) => (current?.error ? current : null)),
    discard: () => setDraft(null),
  };
}

export const isJsonObject = (parsed: unknown): string | null =>
  parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed)
    ? null
    : 'Enter a JSON object: { … }';

export const isJsonList = (parsed: unknown): string | null =>
  Array.isArray(parsed) ? null : 'Enter a JSON list: [ … ]';
