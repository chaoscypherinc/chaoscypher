// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import table from './sentRefSamples.json';
import { parseSentRef, renderChunkWithHighlights } from '../chunkHighlight';

describe('parseSentRef', () => {
  // The backend's `parse_sent_ref` test reads the same file: one grammar, two readers.
  it.each(table.samples)('reads $ref as the backend does', ({ ref, cites }) => {
    expect(parseSentRef(ref, 100)).toEqual((cites ?? []).map((n) => n - 1));
  });

  it('keeps to the sentences the chunk has', () => {
    expect(parseSentRef('S2-S9', 4)).toEqual([1, 2, 3]);
    expect(parseSentRef('S7,S9', 4)).toEqual([]);
    expect(parseSentRef(`S1-S${table.max_sentences}`, 3)).toEqual([0, 1, 2]);
  });
});

describe('renderChunkWithHighlights', () => {
  it('returns raw content when sentRef is undefined', () => {
    expect(renderChunkWithHighlights('hello world')).toBe('hello world');
  });

  it('returns raw content when chunkMetadata has no offsets', () => {
    expect(renderChunkWithHighlights('hello world', 'S1', {})).toBe('hello world');
  });

  it('returns raw content when sentRef has no valid references', () => {
    expect(
      renderChunkWithHighlights('hello world', 'garbage', {
        sentence_offsets: [{ start: 0, end: 5 }],
      }),
    ).toBe('hello world');
  });

  it('returns raw content when highlight ranges are out of bounds', () => {
    expect(
      renderChunkWithHighlights('hello world', 'S99', {
        sentence_offsets: [{ start: 0, end: 5 }],
      }),
    ).toBe('hello world');
  });

  it('marks nothing for a reference past the cap', () => {
    const { container } = render(
      <>
        {renderChunkWithHighlights('One. Two.', 'S2, S1-S10000, S2', {
          sentence_offsets: [
            { start: 0, end: 4 },
            { start: 5, end: 9 },
          ],
        })}
      </>,
    );
    expect(container.textContent).toBe('One. Two.');
    // 10,002 sentences: unreadable, as the backend reads it.
    expect(container.querySelectorAll('mark')).toHaveLength(0);
  });

  it('marks each cited sentence once', () => {
    const { container } = render(
      <>
        {renderChunkWithHighlights('One. Two.', 'S2;1,S2', {
          sentence_offsets: [
            { start: 0, end: 4 },
            { start: 5, end: 9 },
          ],
        })}
      </>,
    );
    expect(container.textContent).toBe('One. Two.');
    expect([...container.querySelectorAll('mark')].map((m) => m.textContent)).toEqual([
      'One.',
      'Two.',
    ]);
  });
});
