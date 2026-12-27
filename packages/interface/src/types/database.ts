// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

// Database types, by the names the frontend uses for the API's own

import type { components } from './generated/api';

export type DatabaseInfo = components['schemas']['DatabaseResponse'];

/** `GET /databases/current`: the active database, and its one-line notice when it has one. */
export type CurrentDatabase = components['schemas']['CurrentDatabaseResponse'];

export type DatabaseCreate = components['schemas']['DatabaseCreateRequest'];
