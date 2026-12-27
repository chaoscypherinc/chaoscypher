// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Characters nobody sees although Unicode calls them letters, marks or
 * symbols: fillers and variation selectors.
 */
const BLANK_BUT_PRINTABLE =
  '\\u034f\\u115f\\u1160\\u17b4\\u17b5\\u180b-\\u180d\\u180f\\u2800\\u3164\\ufe00-\\ufe0f\\uffa0' +
  '\\u{e0100}-\\u{e01ef}';

/** Those, every "Other" and "Separator" character, but not the ordinary space. */
const UNSEEN = `(?! )[\\p{C}\\p{Z}${BLANK_BUT_PRINTABLE}]`;

/**
 * Combining marks that can cover or strike what stands beside them: enclosing
 * ones, and any that is not among the first four on a letter (four are enough
 * for the scripts that need them; the bound also keeps the search linear). A
 * blank or enclosing one shows as its escape, so no mark after it is on a letter.
 */
const LOOSE_MARK =
  '\\p{Me}|(?<!\\p{L}\\p{M}{0,3})\\p{M}' +
  `|(?<=[\\p{Me}${BLANK_BUT_PRINTABLE}]\\p{M}{0,3})\\p{M}`;

/** A mark on an escape that JSON wrote: the `n` of `\n` is not its letter. */
const MARK_ON_ESCAPE = '(?<=\\\\(?:u[\\da-f]{4}|[^u])\\p{M}{0,3})\\p{M}';

// eslint-disable-next-line no-misleading-character-class -- each mark is meant on its own
const HIDDEN = new RegExp(`${UNSEEN}|${LOOSE_MARK}|${MARK_ON_ESCAPE}`, 'gu');

const SHORT: Record<string, string> = { '\t': '\\t', '\n': '\\n', '\r': '\\r' };

function escapeOf(char: string): string {
  const code = char.codePointAt(0) ?? 0;
  if (char in SHORT) return SHORT[char];
  if (code <= 0xff) return `\\x${code.toString(16).padStart(2, '0')}`;
  if (code <= 0xffff) return `\\u${code.toString(16).padStart(4, '0')}`;
  return `\\U${code.toString(16).padStart(8, '0')}`;
}

/**
 * `text` with every character that hides, covers or moves something written as
 * its escape: control characters, line separators, direction marks, zero-width
 * characters, unusual spaces and loose combining marks. A backslash is doubled,
 * so a typed `\u202e` does not read as the real character.
 *
 * The terminal chat follows the same rule: `visible_text` in the CLI's
 * `utils/console.py`.
 */
export function visibleText(text: string): string {
  return text.replace(/\\/g, '\\\\').replace(HIDDEN, escapeOf);
}

/** `value` as indented JSON, written so that nothing in it is hidden. */
export function visibleJson(value: unknown): string {
  // JSON doubles the backslashes itself; its own line breaks are the layout.
  return (JSON.stringify(value, null, 2) ?? 'null')
    .split('\n')
    .map((line) => line.replace(HIDDEN, escapeOf))
    .join('\n');
}
