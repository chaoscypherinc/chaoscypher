// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/** Whether a configuration value holds a variable reference (`{{ steps.… }}`, `{{ inputs.… }}`). */
export function isFieldReference(value: unknown): boolean {
  return typeof value === 'string' && /\{\{\s*(steps|inputs)\.[^}]+\}\}/.test(value);
}
