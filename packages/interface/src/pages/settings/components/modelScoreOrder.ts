// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

type SuiteTotal = { total: number | null } | null;

/**
 * Sort key for the leaderboard's rule that a score from part of a suite never
 * ranks above whole ones: 1 when the row ran fewer items of any of its suites
 * than the fullest row did, else 0.
 */
export function partialRank<T>(rows: T[], suitesOf: (row: T) => SuiteTotal[]): (row: T) => 0 | 1 {
  const fullest: number[] = [];
  for (const row of rows) {
    suitesOf(row).forEach((s, i) => {
      fullest[i] = Math.max(fullest[i] ?? 0, s?.total ?? 0);
    });
  }
  return (row) => (suitesOf(row).some((s, i) => s?.total != null && s.total < fullest[i]) ? 1 : 0);
}
