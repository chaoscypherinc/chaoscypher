// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Saving a template's edits without undoing anyone else's.
 *
 * The API replaces `properties` whole, and an editor's copy of the list is as
 * old as the page. So only the fields the person changed are sent, and a
 * changed property list is laid over the template as the server has it now.
 */

import { templateApi } from './templates';
import type { Template } from '../../types';

type Property = Template['properties'][number];

const EDITABLE = ['name', 'description', 'properties', 'icon', 'color'] as const;

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/** `current` with what the person did to the list, property by property (by name). */
function applyPropertyEdits(shown: Property[], edited: Property[], current: Property[]): Property[] {
  if (same(shown, current)) return edited;
  const shownByName = new Map(shown.map((property) => [property.name, property]));
  const editedByName = new Map(edited.map((property) => [property.name, property]));
  const currentNames = new Set(current.map((property) => property.name));
  const changed = (property: Property) => !same(shownByName.get(property.name), property);
  return [
    ...current
      .filter(({ name }) => !shownByName.has(name) || editedByName.has(name))
      .map((property) => {
        const mine = editedByName.get(property.name);
        return mine && changed(mine) ? mine : property;
      }),
    ...edited.filter((property) => !currentNames.has(property.name) && changed(property)),
  ];
}

/**
 * Save what differs between the template as the editor first showed it and as
 * the person left it. Nothing changed, nothing sent.
 */
export async function saveTemplateEdits(
  shown: Template,
  edited: Partial<Template>,
): Promise<Template> {
  const updates: Partial<Template> = Object.fromEntries(
    EDITABLE.filter((field) => field in edited && !same(shown[field] || null, edited[field] || null))
      .map((field) => [field, edited[field]]),
  );
  if (Object.keys(updates).length === 0) return shown;
  if (updates.properties) {
    const current = await templateApi.get(shown.id);
    updates.properties = applyPropertyEdits(
      shown.properties ?? [],
      updates.properties,
      current.properties ?? [],
    );
  }
  return templateApi.update(shown.id, updates);
}
