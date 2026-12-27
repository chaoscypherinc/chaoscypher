// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Schema field types and JSON Schema converters for SchemaFieldBuilder.
 *
 * Lives in its own file so SchemaFieldBuilder.tsx is Fast-Refresh-clean.
 */
import type { FieldType } from '../../types/dataflow';

/**
 * Field definition for the builder
 */
export interface SchemaField {
  id: string;
  name: string;
  type: FieldType;
  description: string;
  required: boolean;
  defaultValue?: string;
  enumValues?: string[];
  /** The JSON Schema property the field was read from; absent on a new field. */
  source?: Record<string, unknown>;
}

function generateId(): string {
  return `field-${Date.now()}-${Math.random().toString(36).substr(2, 9)}`;
}

/** The parts of a property the form shows and can change. */
function shownParts(prop: Record<string, unknown>) {
  return {
    type: (prop.type as FieldType) || 'string',
    description: (prop.description as string) || '',
    defaultValue:
      prop.default === undefined
        ? undefined
        : typeof prop.default === 'object'
          ? JSON.stringify(prop.default)
          : String(prop.default),
    enumValues: prop.enum as string[] | undefined,
  };
}

/** Read a default typed as text back as the field's type. */
function parseDefault(text: string, type: string): unknown {
  switch (type) {
    case 'number':
      return parseFloat(text);
    case 'integer':
      return parseInt(text, 10);
    case 'boolean':
      return text.toLowerCase() === 'true';
    case 'object':
    case 'array':
      try {
        return JSON.parse(text);
      } catch {
        return text;
      }
    default:
      return text;
  }
}

/** One field as a JSON Schema property: what it was read from, plus what was edited. */
function fieldToProperty(field: SchemaField): Record<string, unknown> {
  const before = field.source ? shownParts(field.source) : null;
  const prop: Record<string, unknown> = { ...field.source };

  if (before?.type !== field.type) {
    prop.type = field.type === 'any' ? 'string' : field.type;
    delete prop.items;
    delete prop.properties;
  }
  if ((before?.description ?? '') !== field.description) {
    if (field.description) prop.description = field.description;
    else delete prop.description;
  }
  if ((before?.defaultValue ?? '') !== (field.defaultValue ?? '')) {
    if (field.defaultValue) prop.default = parseDefault(field.defaultValue, field.type);
    else delete prop.default;
  }
  if (JSON.stringify(before?.enumValues ?? []) !== JSON.stringify(field.enumValues ?? [])) {
    if (field.enumValues?.length) prop.enum = field.enumValues;
    else delete prop.enum;
  }
  return prop;
}

/**
 * Convert SchemaFields to JSON Schema format.
 *
 * `base` is the schema the fields were read from. Whatever the form does not
 * show (nested properties, formats, additionalProperties) is kept from it.
 */
export function fieldsToJsonSchema(
  fields: SchemaField[],
  base: Record<string, unknown> = {},
): Record<string, unknown> {
  const { properties: baseProperties, required: baseRequired, ...rest } = base;
  if (fields.length === 0 && !baseProperties) return base;

  const named = fields.filter((field) => field.name);
  const described = new Set(Object.keys((baseProperties as object | undefined) ?? {}));
  const undescribed = ((baseRequired as string[] | undefined) ?? []).filter(
    (name) => !described.has(name),
  );
  const required = [...undescribed, ...named.filter((f) => f.required).map((f) => f.name)];

  return {
    type: 'object',
    ...rest,
    properties: Object.fromEntries(named.map((f) => [f.name, fieldToProperty(f)])),
    ...(required.length > 0 && { required }),
  };
}

/**
 * Convert JSON Schema to SchemaFields
 */
export function jsonSchemaToFields(schema: Record<string, unknown> | null): SchemaField[] {
  if (!schema || typeof schema !== 'object') return [];

  const properties = (schema.properties as Record<string, Record<string, unknown>>) || {};
  const requiredFields = (schema.required as string[]) || [];

  return Object.entries(properties).map(([name, prop]) => ({
    id: generateId(),
    name,
    ...shownParts(prop),
    required: requiredFields.includes(name),
    source: prop,
  }));
}
