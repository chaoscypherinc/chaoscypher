// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useSelection } from '../../../hooks/useSelection';
import type { UnifiedSource } from '../../../types';

interface UseSourcesSelectionReturn {
  selectedIds: Set<string>;
  /** The ticked sources, in the order they are listed. */
  selectedSources: UnifiedSource[];
  toggle: (id: string) => void;
  toggleAll: () => void;
  deselectAll: () => void;
  selectedCount: number;
}

/** The ticked rows of the sources list, from the sources on screen (see {@link useSelection}). */
export function useSourcesSelection(sources: UnifiedSource[]): UseSourcesSelectionReturn {
  const { selected, toggle, toggleAll, clear, selectedCount } = useSelection(
    sources.map((source) => source.id),
  );
  return {
    selectedIds: selected,
    selectedSources: sources.filter((source) => selected.has(source.id)),
    toggle,
    toggleAll,
    deselectAll: clear,
    selectedCount,
  };
}
