// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../client';

function answer(status: number, body: string, type: string) {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(new Response(body, { status, headers: { 'Content-Type': type } })),
  );
}

describe('what the user reads for a 5xx', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('is the reason for a 503 from the backend', async () => {
    const message = 'Queue service unavailable: Valkey cannot be reached';
    answer(503, JSON.stringify({ error: 'EXTERNAL_SERVICE_ERROR', message }), 'application/json');
    await expect(apiClient.get('/queue/tasks')).rejects.toMatchObject({ status: 503, message });
  });

  it.each([
    [503, '<html>503 Service Temporarily Unavailable</html>', 'text/html'],
    [500, JSON.stringify({ error: 'INTERNAL_ERROR', message: 'inner words' }), 'application/json'],
  ])('is the general text for a %i without one', async (status, body, type) => {
    answer(status, body, type);
    await expect(apiClient.get('/queue/tasks')).rejects.toMatchObject({
      status,
      message: 'A server error occurred. Please try again later.',
    });
  });
});
