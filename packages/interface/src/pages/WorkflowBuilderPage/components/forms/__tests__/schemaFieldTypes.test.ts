// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';
import { fieldsToJsonSchema, jsonSchemaToFields } from '../schemaFieldTypes';

const schema = {
  type: 'object',
  additionalProperties: false,
  properties: {
    limit: { type: 'integer', default: 5, minimum: 1 },
    options: { type: 'object', properties: { deep: { type: 'boolean' } }, default: { deep: true } },
    names: { type: 'array', items: { type: 'string' } },
    mode: { type: 'string', enum: ['a', 'b'], default: 'a' },
  },
  required: ['limit'],
};

describe('workflow schema fields', () => {
  it('gives back a schema nobody edited exactly as it was', () => {
    expect(fieldsToJsonSchema(jsonSchemaToFields(schema), schema)).toEqual(schema);
    expect(fieldsToJsonSchema(jsonSchemaToFields({}), {})).toEqual({});
  });

  it('changes only what was edited', () => {
    const fields = jsonSchemaToFields(schema).map((f) =>
      f.name === 'limit' ? { ...f, defaultValue: '7', description: 'How many', required: false } : f,
    );

    expect(fieldsToJsonSchema(fields, schema)).toEqual({
      type: 'object',
      additionalProperties: false,
      properties: {
        ...schema.properties,
        limit: { type: 'integer', default: 7, minimum: 1, description: 'How many' },
      },
    });
  });

  it('writes new fields and drops removed ones', () => {
    const fields = [
      ...jsonSchemaToFields(schema).filter((f) => f.name === 'mode'),
      { id: 'x', name: 'title', type: 'string' as const, description: '', required: true },
    ];

    expect(fieldsToJsonSchema(fields, schema)).toEqual({
      type: 'object',
      additionalProperties: false,
      properties: { mode: schema.properties.mode, title: { type: 'string' } },
      required: ['title'],
    });
  });
});
