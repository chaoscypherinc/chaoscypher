// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';

import { visibleJson, visibleText } from '../visibleText';
// The terminal chat's rule (the CLI's test_visible_text.py) pins the same table.
import samples from './visibleText.samples.json';

describe('visibleText', () => {
  it.each(samples.text)('%s', (_name, text, shown) => {
    expect(visibleText(text)).toBe(shown);
  });
});

describe('visibleJson', () => {
  it('keeps its own line breaks and escapes what the values hide', () => {
    expect(visibleJson({ 'k\u202e': 'a\n\u200b\\u202e' })).toBe(
      '{\n  "k\\u202e": "a\\n\\u200b\\\\u202e"\n}',
    );
  });

  it.each(samples.json)('%s', (_name, value, shown) => {
    expect(visibleJson(value)).toBe(shown);
  });

  it('stays quick on a long run of marks', () => {
    const start = performance.now();
    visibleJson(`a${'\u0301'.repeat(200_000)}`);
    expect(performance.now() - start).toBeLessThan(2000);
  });
});
