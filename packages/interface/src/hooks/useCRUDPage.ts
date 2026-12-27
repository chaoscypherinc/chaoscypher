// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * What the Entities, Relationships and Templates pages share: the list a page
 * at a time, the rows ticked on it, the bulk delete, and the create/edit dialog.
 */

import { useState } from 'react';
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { useBulkOperation } from './useBulkOperation';
import { useSelection } from './useSelection';
import { useNotification } from '../contexts/useNotification';
import { logger } from '../utils/logger';
import type { LoadQuery } from '../utils/loadState';

/** Rows on a page of these lists. */
export const LIST_PAGE_SIZE = 50;

interface ListPage<T> {
  items: T[];
  /** How many there are in all, past this page. */
  total: number;
}

interface UseCRUDPageOptions<T> {
  /** The resource in API paths, and the start of its query keys ('nodes'). */
  entityName: string;
  /** What one and several are called in messages ('entity', 'entities'). */
  singular: string;
  plural: string;
  /** Load one page, or the whole list when `rowsToShow` is given. */
  load: (page: number) => Promise<ListPage<T>>;
  /** What the server orders the whole list by, for a `load` that asks for an order. */
  sort?: { sortField: string; sortDirection: string };
  /** For a list the server gives whole: which of it to show. The hook pages it. */
  rowsToShow?: (items: T[]) => T[];
  /** Whether a row can be ticked (default: every row). */
  canSelect?: (item: T) => boolean;
}

interface UseCRUDPageReturn<T> {
  /** The rows on screen */
  data: T[];
  /** The list's load, for `combineLoads` */
  query: LoadQuery;
  /** Everything the last load brought: this page, or the whole list with `rowsToShow` */
  loaded: T[];
  total: number;
  page: number;
  totalPages: number;
  setPage: (page: number) => void;
  /** The ticked rows, all of them on screen */
  selectedIds: Set<string>;
  handleSelectAll: () => void;
  handleSelectItem: (itemId: string) => void;
  /** Load the list again, and every cached view of the resource */
  reload: () => Promise<void>;
  dialogOpen: boolean;
  /** The row being edited, as the dialog opened with it (null for create) */
  editingEntity: T | null;
  handleCreate: () => void;
  handleEdit: (entity: T) => void;
  handleCloseDialog: () => void;
  /** Ask before deleting the ticked rows */
  handleBulkDelete: () => void;
  confirmBulkDelete: () => Promise<void>;
  cancelBulkDelete: () => void;
  bulkDeleteConfirm: { open: boolean; message: string };
  progressDialog: React.ReactElement;
}

export function useCRUDPage<T extends { id: string }>({
  entityName,
  singular,
  plural,
  load,
  sort,
  rowsToShow,
  canSelect = () => true,
}: UseCRUDPageOptions<T>): UseCRUDPageReturn<T> {
  const queryClient = useQueryClient();
  const { execute: executeBulkOperation, progressDialog } = useBulkOperation();
  const { notify } = useNotification();
  const [page, setPage] = useState(1);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [editingEntity, setEditingEntity] = useState<T | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);

  // Another order is another list: it starts at its first page.
  const order = sort ? `${sort.sortField} ${sort.sortDirection}` : '';
  const [pagedOrder, setPagedOrder] = useState(order);
  if (order !== pagedOrder) {
    setPagedOrder(order);
    setPage(1);
  }

  const query = useQuery<ListPage<T>>({
    queryKey: [entityName, 'page', order, rowsToShow ? 'all' : page],
    queryFn: () => load(page),
    // The rows stay on screen while the next page or order loads.
    placeholderData: keepPreviousData,
    // The page is where a person edits and deletes: always look again on arrival.
    staleTime: 0,
  });

  const loaded = query.data?.items ?? [];
  const rows = rowsToShow ? rowsToShow(loaded) : loaded;
  const total = rowsToShow ? rows.length : (query.data?.total ?? 0);
  const totalPages = Math.max(1, Math.ceil(total / LIST_PAGE_SIZE));
  // The last page was emptied (or a filter shortened the list): step back.
  if (query.data && page > totalPages) setPage(totalPages);
  const data = rowsToShow ? rows.slice((page - 1) * LIST_PAGE_SIZE, page * LIST_PAGE_SIZE) : rows;

  const selection = useSelection(data.filter(canSelect).map((item) => item.id));
  const count = (n: number) => `${n} ${n === 1 ? singular : plural}`;

  const reload = () => queryClient.invalidateQueries({ queryKey: [entityName] });

  const confirmBulkDelete = async () => {
    setConfirmOpen(false);
    const operations = [...selection.selected].map((id) => ({
      operation: 'delete' as const,
      data: { id },
    }));
    if (operations.length === 0) return;
    try {
      const result = await executeBulkOperation(entityName, operations);
      notify(
        `Deleted ${count(result.success)}${result.failed > 0 ? `, ${result.failed} failed` : ''}`,
        result.failed > 0 ? 'warning' : 'success',
      );
      selection.clear();
    } catch (err) {
      logger.error(`Failed to delete ${plural}:`, err);
      notify(`Failed to delete some ${plural}`, 'error');
    }
    // After a failure too: an earlier batch may have gone through.
    await reload();
  };

  return {
    data,
    query,
    loaded,
    total,
    page,
    totalPages,
    setPage,
    selectedIds: selection.selected,
    handleSelectAll: selection.toggleAll,
    handleSelectItem: selection.toggle,
    reload,
    dialogOpen,
    editingEntity,
    handleCreate: () => {
      setEditingEntity(null);
      setDialogOpen(true);
    },
    handleEdit: (entity) => {
      setEditingEntity(entity);
      setDialogOpen(true);
    },
    handleCloseDialog: () => {
      setDialogOpen(false);
      setEditingEntity(null);
    },
    handleBulkDelete: () => {
      if (selection.selectedCount > 0) setConfirmOpen(true);
    },
    confirmBulkDelete,
    cancelBulkDelete: () => setConfirmOpen(false),
    bulkDeleteConfirm: {
      open: confirmOpen && selection.selectedCount > 0,
      message: `Are you sure you want to delete ${count(selection.selectedCount)}?`,
    },
    progressDialog,
  };
}
