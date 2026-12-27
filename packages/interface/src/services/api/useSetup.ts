// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TanStack Query hooks for what the server knows about this browser: how it got here, and
 * whether it needs the setup code. Used by the setup wizard's account step and the network
 * access settings. Creating the account is no cacheable read and stays a handler there.
 *
 * `retry: false`: a failure falls through to the plain form at once. The server decides
 * again when the form is sent, and its answer brings up what was missing.
 */

import { useQuery } from '@tanstack/react-query';

import { authApi } from './auth';
import { settingsApi, type AccessHint } from './settings';

const ACCESS_HINT_QUERY_KEY = ['settings', 'access-hint'] as const;
const SETUP_CODE_NEEDED_QUERY_KEY = ['auth', 'setup-code-needed'] as const;

/** How did this browser reach the server? */
export function useAccessHint() {
  return useQuery<AccessHint>({
    queryKey: ACCESS_HINT_QUERY_KEY,
    queryFn: () => settingsApi.getAccessHint(),
    retry: false,
  });
}

/** Must this browser give the setup code to create the account? */
export function useSetupCodeNeeded() {
  return useQuery<boolean>({
    queryKey: SETUP_CODE_NEEDED_QUERY_KEY,
    queryFn: async () => (await authApi.getStatus()).setup_code_needed,
    retry: false,
  });
}
