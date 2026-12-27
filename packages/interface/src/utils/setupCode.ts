// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The setup code from the link in the server's log (`/setup#code=...`).
 *
 * Imported first in `main.tsx`: it takes the code out of the address before the router
 * reads it, so it stays out of the history, a copied address and a bug report. It is held
 * in memory only; a reload forgets it, and the person types it in.
 */

let code = '';

export function takeSetupCodeFromAddress(): void {
  const found = /^#code=([^&]+)$/.exec(window.location.hash);
  if (!found) return;
  try {
    code = decodeURIComponent(found[1] ?? '');
  } catch {
    code = '';
  }
  const { pathname, search } = window.location;
  window.history.replaceState(window.history.state, '', pathname + search);
}

/** The code the address carried, or an empty text. */
export function setupCodeFromAddress(): string {
  return code;
}

/** Forget it: the account exists. */
export function forgetSetupCode(): void {
  code = '';
}

takeSetupCodeFromAddress();
