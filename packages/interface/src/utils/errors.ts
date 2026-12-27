// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Error helpers for narrowing `unknown` caught values down to user-displayable
 * strings. Centralised here so every component doesn't have to re-invent the
 * `ApiClientError | Error | string | unknown` ladder.
 */

interface HttpLikeError {
  response?: {
    data?: {
      // Unified envelope (2026-04-18 backend change): {error, message, details}.
      // `message` is the human-readable string; `error` is a stable machine code.
      message?: string;
      error?: string;
      details?: unknown;
      // Legacy FastAPI shape (still surfaces in rare edge cases, e.g. before
      // the server-side http_exception_handler runs): {detail: "..."}.
      detail?: string | { message?: string; code?: string };
    };
    status?: number;
  };
  message?: string;
  code?: string;
  name?: string;
}

/** Error types whose sentence we wrote ourselves; it already says what it is about. */
const OWN_RULES = new Set(['tag_rule', 'value_error', 'assertion_error']);

/** The field a validation error is about ("limits.0.name"), without where it was sent ("body"). */
function fieldOf(loc: unknown): string {
  return Array.isArray(loc) ? loc.slice(1).join('.') : '';
}

/**
 * The first field message of a 422 validation envelope, when there is one.
 *
 * The API's validation handler answers `{error: "VALIDATION_FAILED", message:
 * "Request body failed validation", details: {errors: [{msg, loc, ...}]}}`:
 * the top message is generic and the words the user needs (a tag rule's
 * refusal, say) are in the first error's `msg`. Pydantic's own sentences
 * ("Field required") do not name the field, so it is put in front of them. Shared by the API client's
 * error normaliser and {@link getApiErrorMessage} so both show the same text.
 */
export function firstValidationMessage(data: unknown): string | undefined {
  if (!data || typeof data !== 'object') return undefined;
  const details = (data as { details?: unknown }).details;
  if (!details || typeof details !== 'object') return undefined;
  const errors = (details as { errors?: unknown }).errors;
  if (!Array.isArray(errors) || errors.length === 0) return undefined;
  const first: unknown = errors[0];
  if (!first || typeof first !== 'object') return undefined;
  const msg = (first as { msg?: unknown }).msg;
  if (typeof msg !== 'string' || !msg.trim()) return undefined;
  const { type, loc } = first as { type?: unknown; loc?: unknown };
  const field = typeof type === 'string' && !OWN_RULES.has(type) ? fieldOf(loc) : '';
  return field ? `${field}: ${msg}` : msg;
}

/**
 * Best-effort extraction of a user-facing message from a caught error.
 *
 * Order of preference:
 *   0. the first field message of a 422 validation envelope
 *      (`details.errors[0].msg`, see {@link firstValidationMessage})
 *   1. `error.response.data.message` (unified envelope, primary)
 *   2. `error.response.data.detail.message` (legacy nested ErrorDetail)
 *   3. `error.response.data.detail` when string (oldest FastAPI shape)
 *   4. `error.message` (standard Error fallback)
 *   5. String representation of the value
 */
export function getApiErrorMessage(err: unknown): string {
  if (!err) return 'Unknown error';

  if (typeof err === 'string') return err;

  const extractBody = (body: HttpLikeError['response']): string | undefined => {
    if (!body?.data) return undefined;
    const data = body.data;
    const fieldMessage = firstValidationMessage(data);
    if (fieldMessage) return fieldMessage;
    if (typeof data.message === 'string') return data.message;
    if (data.detail && typeof data.detail === 'object' && typeof data.detail.message === 'string') {
      return data.detail.message;
    }
    if (typeof data.detail === 'string') return data.detail;
    return undefined;
  };

  if (err instanceof Error) {
    const httpErr = err as HttpLikeError;
    return extractBody(httpErr.response) ?? err.message;
  }

  if (typeof err === 'object') {
    const httpErr = err as HttpLikeError;
    const fromBody = extractBody(httpErr.response);
    if (fromBody) return fromBody;
    if (httpErr.message) return httpErr.message;
  }

  try {
    return JSON.stringify(err);
  } catch {
    return String(err);
  }
}

/** The stable machine code of a caught API error, or undefined. */
export function getApiErrorCode(err: unknown): string | undefined {
  if (!err || typeof err !== 'object') return undefined;
  const data = (err as HttpLikeError).response?.data;
  return (
    data?.error ??
    (data?.detail && typeof data.detail === 'object' ? data.detail.code : undefined)
  );
}

/**
 * True when a caught error is the templates API's 409 "template in use"
 * conflict (machine code `TEMPLATE_IN_USE` in the unified envelope).
 *
 * Matches on HTTP status + the stable error code — never on the
 * human-readable message, which the backend rewrites (the public 409
 * message is "Template cannot be deleted because it is in use").
 */
export function isTemplateInUseError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const e = err as HttpLikeError & { status?: number | null };
  const status = e.status ?? e.response?.status ?? null;
  if (status !== 409) return false;
  const code = getApiErrorCode(err);
  // A 409 from a template delete without a readable code still means "in
  // use" — the endpoint has no other conflict cause.
  return code === undefined || code === 'TEMPLATE_IN_USE';
}

/**
 * Returns true when the caught value looks like a "request was aborted by the
 * caller" error from fetch or the API client.
 */
export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const e = err as HttpLikeError;
  return e.name === 'AbortError' || e.code === 'ERR_CANCELED';
}
