// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { lazy, Suspense } from 'react';
import type { ComponentProps } from 'react';
import type { PackSelect as PackSelectComponent } from './PackSelect';

// PackSelect brings MUI Autocomplete (~7 kB brotlied). One static import of it
// anywhere the app shell reaches puts it in the first load and over the
// .size-limit.js budget, so every dialog takes it from here.
const Loaded = lazy(() => import('./PackSelect').then((m) => ({ default: m.PackSelect })));

/** {@link PackSelectComponent}, loaded when it is first shown. */
export function PackSelect(props: ComponentProps<typeof PackSelectComponent>) {
  return (
    <Suspense fallback={null}>
      <Loaded {...props} />
    </Suspense>
  );
}
