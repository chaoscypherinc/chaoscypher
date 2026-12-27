// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Axis ticks from 0 to at least `max`, on steps of 1, 2 or 5 (times a power
 * of ten), three to six of them. A `max` of 0 still gets an axis.
 */
export function niceTicks(max: number): number[] {
  const rough = (max > 0 ? max : 1) / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((n) => n * power).find((candidate) => candidate >= rough) ?? 10 * power;
  const count = Math.max(1, Math.ceil((max > 0 ? max : 1) / step - 1e-9));
  // Rounded: 3 * 0.1 is not 0.3.
  return Array.from({ length: count + 1 }, (_, i) => Number((i * step).toPrecision(12)));
}

/** The longest label the axis has room for. */
const MAX_LABEL_LENGTH = 5;

/**
 * The ticks as text, with `unit`. When one would be too long for the axis, all
 * are shortened (150k, 12M) and the unit is left to the axis title.
 */
export function tickLabels(ticks: number[], unit = ''): string[] {
  const full = ticks.map((tick) => `${tick}${unit}`);
  if (full.every((label) => label.length <= MAX_LABEL_LENGTH)) return full;
  const over = (tick: number, size: number) => Number((tick / size).toPrecision(12));
  return ticks.map((tick) => {
    if (tick >= 1e6) return `${over(tick, 1e6)}M`;
    return tick >= 1e3 ? `${over(tick, 1e3)}k` : `${tick}`;
  });
}
