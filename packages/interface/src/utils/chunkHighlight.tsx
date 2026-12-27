// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import React from 'react';
import { HighlightColor } from '../theme/colors';

/** The backend's `MAX_SENT_REF_SENTENCES`: a reference citing more is unreadable. */
const MAX_SENT_REF_SENTENCES = 10_000;

/** The backend's `is_sent_ref`: sentences and ranges in a list, the `S` needed on the first only. */
const SENT_REF_PATTERN = /^S[0-9]{1,9}(?:\s*[-,;]\s*S?[0-9]{1,9})*$/;

/**
 * The 0-based sentences a sent_ref ("S2,S5", "S3-S5", "S1;2") cites among a
 * chunk's `sentenceCount`, sorted, each once; `[]` when it is not a reference.
 *
 * Reads what the backend's `parse_sent_ref` reads (`sentRefSamples.json` tests
 * both). The reference can come from a link (`?sentence=`), so its numbers are
 * never walked past the chunk.
 */
export function parseSentRef(sentRef: string, sentenceCount: number): number[] {
  const ref = sentRef.trim();
  if (!SENT_REF_PATTERN.test(ref)) return [];
  const indices = new Set<number>();
  let cited = 0;
  for (const part of ref.split(/[,;]/)) {
    let start = Infinity;
    let end = 0;
    for (const [numeral] of part.matchAll(/[0-9]+/g)) {
      start = Math.min(start, Number(numeral));
      end = Math.max(end, Number(numeral));
    }
    cited += end - start + 1;
    if (start < 1 || cited > MAX_SENT_REF_SENTENCES) return [];
    for (let n = start; n <= Math.min(end, sentenceCount); n++) indices.add(n - 1);
  }
  return [...indices].sort((a, b) => a - b);
}

/**
 * Render chunk content with highlighted sentences based on sent_ref and
 * sentence_offsets.
 */
export function renderChunkWithHighlights(
  content: string,
  sentRef?: string,
  chunkMetadata?: Record<string, unknown>,
): React.ReactNode {
  if (!sentRef || !chunkMetadata) return content;

  const offsets = chunkMetadata.sentence_offsets as
    | Array<{ start: number; end: number }>
    | undefined;
  if (!offsets || offsets.length === 0) return content;

  const highlightRanges = parseSentRef(sentRef, offsets.length).map((i) => offsets[i]);

  if (highlightRanges.length === 0) return content;

  highlightRanges.sort((a, b) => a.start - b.start);

  const segments: React.ReactNode[] = [];
  let pos = 0;
  highlightRanges.forEach((range, idx) => {
    if (range.start > pos) {
      segments.push(content.slice(pos, range.start));
    }
    segments.push(
      <mark
        key={idx}
        style={{ backgroundColor: HighlightColor, borderRadius: '2px', padding: '0 1px' }}
      >
        {content.slice(range.start, range.end)}
      </mark>,
    );
    pos = range.end;
  });
  if (pos < content.length) {
    segments.push(content.slice(pos));
  }

  return <>{segments}</>;
}
