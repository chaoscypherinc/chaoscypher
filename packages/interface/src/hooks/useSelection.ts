// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Generic Selection State Hook
 *
 * Manages a set of selected item IDs with toggle, toggle-all, clear, and
 * membership-check operations. A selection only ever holds rows that are on
 * screen: the caller names them, and a ticked row that leaves (another page,
 * another filter, deleted elsewhere) is dropped, so a bulk action can never
 * reach a row the person cannot see.
 */

import { useState, useCallback } from 'react';

interface UseSelectionReturn<T extends string | number> {
  /** The ticked rows, all of them on screen */
  selected: Set<T>;
  /** Toggle selection of a single item */
  toggle: (id: T) => void;
  /** Tick every row on screen, or none when they all are */
  toggleAll: () => void;
  /** Clear all selections */
  clear: () => void;
  /** Check if an item is selected */
  isSelected: (id: T) => boolean;
  /** Number of currently selected items */
  selectedCount: number;
}

/**
 * Hook for managing selection state in lists and tables
 *
 * @typeParam T - The type of item IDs (string or number)
 * @param onScreen - The IDs of the rows on screen that can be ticked
 *
 * @example
 * ```tsx
 * const selection = useSelection(rows.map(row => row.id));
 *
 * <Checkbox checked={selection.isSelected(row.id)} onChange={() => selection.toggle(row.id)} />
 * <Button onClick={() => handleDelete([...selection.selected])}>
 *   Delete ({selection.selectedCount})
 * </Button>
 * ```
 */
export function useSelection<T extends string | number = string>(
  onScreen: readonly T[],
): UseSelectionReturn<T> {
  const [ticked, setTicked] = useState<Set<T>>(new Set());

  const visible = new Set(onScreen);
  const kept = [...ticked].filter((id) => visible.has(id));
  const selected = kept.length === ticked.size ? ticked : new Set(kept);
  // Forget rows that left, so they do not come back ticked with their page.
  if (selected !== ticked) setTicked(selected);

  const toggle = useCallback((id: T) => {
    setTicked((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }, []);

  const toggleAll = () => {
    setTicked(selected.size === visible.size ? new Set() : visible);
  };

  const clear = useCallback(() => {
    setTicked(new Set());
  }, []);

  return {
    selected,
    toggle,
    toggleAll,
    clear,
    isSelected: (id) => selected.has(id),
    selectedCount: selected.size,
  };
}
