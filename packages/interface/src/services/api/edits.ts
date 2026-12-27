// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Saving a node's or an edge's edits without undoing anyone else's.
 *
 * The API replaces the whole property bag, and an editor's copy of it can be
 * partial (the canvas) or old (a list row, a cached item). So an editor names
 * only what the person changed, and the save puts that on the item as it is now.
 */

type Properties = Record<string, unknown>;

/** What a person changed: a property set to `undefined` was removed. */
export interface Edits {
  label?: string;
  properties?: Properties;
}

interface Editable {
  label?: string;
  properties?: Properties;
}

/** What differs between the item as the editor first showed it and as the person left it. */
export function editsBetween(shown: Editable, edited: Editable): Edits {
  const before = shown.properties ?? {};
  const after = edited.properties ?? {};
  const properties: Properties = {};
  for (const key of new Set([...Object.keys(before), ...Object.keys(after)])) {
    if (JSON.stringify(before[key]) !== JSON.stringify(after[key])) properties[key] = after[key];
  }
  const edits: Edits = {};
  if (edited.label !== undefined && edited.label !== shown.label) edits.label = edited.label;
  if (Object.keys(properties).length > 0) edits.properties = properties;
  return edits;
}

/** Save the edits onto the item as the server has it now; nothing changed, nothing sent. */
export async function saveEdits<T extends Editable, E extends Edits>(
  api: { get: (id: string) => Promise<T>; update: (id: string, updates: E) => Promise<T> },
  id: string,
  edits: E,
): Promise<T> {
  if (Object.keys(edits).length === 0) return api.get(id);
  if (!edits.properties) return api.update(id, edits);
  const current = await api.get(id);
  const properties = Object.fromEntries(
    Object.entries({ ...current.properties, ...edits.properties }).filter(
      ([, value]) => value !== undefined,
    ),
  );
  return api.update(id, { ...edits, properties });
}
