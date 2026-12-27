// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Filter types and JSON converters for the workflow FilterBuilder.
 *
 * Lives in its own file so FilterBuilder.tsx is Fast-Refresh-clean.
 */

/** One filter: the event's `field` must equal the value. */
export interface FilterRule {
  id: string;
  field: string;
  /** The value as the input shows it. */
  text: string;
  /** The value as saved; kept while `text` is unchanged, so an edit elsewhere never retypes it. */
  saved?: unknown;
}

function toText(value: unknown): string {
  return typeof value === 'string' ? value : JSON.stringify(value);
}

let created = 0;

/** A new, empty filter. */
export function emptyFilter(): FilterRule {
  return { id: `filter-${++created}`, field: '', text: '' };
}

/** The value a rule stands for. */
function filterValue({ text, saved }: FilterRule): unknown {
  if (saved === undefined || typeof saved === 'string') return text;
  if (text === toText(saved)) return saved;
  // It was not a string: a new number, true or null stays one.
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/** Whether the rule can never match: an event's fields are plain values. */
export function neverMatches(filter: FilterRule): boolean {
  const value = filterValue(filter);
  return typeof value === 'object' && value !== null;
}

/** Convert FilterRules to the `{field: value}` object the backend stores. */
export function filtersToJson(filters: FilterRule[]): Record<string, unknown> {
  return Object.fromEntries(
    filters.filter((filter) => filter.field).map((filter) => [filter.field, filterValue(filter)]),
  );
}

/** Convert the stored object to FilterRules. */
export function jsonToFilters(json: Record<string, unknown> | null): FilterRule[] {
  return Object.entries(json ?? {}).map(([field, value]) => ({
    ...emptyFilter(),
    field,
    text: toText(value),
    saved: value,
  }));
}
