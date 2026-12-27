// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useState } from 'react';
import { useNavigate } from 'react-router';
import {
  Box,
  Typography,
  Button,
} from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import DeleteSweepIcon from '@mui/icons-material/DeleteSweep';
import LinkIcon from '@mui/icons-material/Link';
import { edgeApi, type EdgeSort } from '../../services/api/edges';
import { editsBetween } from '../../services/api/edits';
import { useUpdateEdge } from '../../services/api/useEdges';
import { useNodeSearch } from '../../services/api/useNodes';
import { useTemplates } from '../../services/api/useTemplates';
import type { Edge, Template } from '../../types';
import { LoadingState } from '../../components/LoadingState';
import { EmptyState } from '../../components/EmptyState';
import { LoadFailed } from '../../components/LoadFailed';
import { filterNonSystemTemplates } from '../../constants/templates';
import { useCRUDPage, LIST_PAGE_SIZE } from '../../hooks/useCRUDPage';
import { useSort } from '../../hooks/useSort';
import { useNotification } from '../../contexts/useNotification';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { usePropertyEditor } from '../../hooks/usePropertyEditor';
import ConfirmDialog from '../../components/ConfirmDialog';
import { EdgeTable } from './EdgeTable';
import { EdgeFormDialog, type EdgeFormData } from './EdgeFormDialog';
import { edgeEnds } from './edgeEnds';
import { combineLoads } from '../../utils/loadState';
import { logger } from '../../utils/logger';

const NO_TEMPLATES: Template[] = [];

export default function EdgesPage() {
  const navigate = useNavigate();
  const { notify } = useNotification();

  // How many entities there are; the dialog's pickers open on the same answer.
  const nodesQuery = useNodeSearch('');
  const tooFewNodes = (nodesQuery.data?.total ?? 0) < 2;
  const edgeTemplatesQuery = useTemplates('edge');
  const templates = filterNonSystemTemplates(edgeTemplatesQuery.data ?? NO_TEMPLATES);
  const allTemplatesQuery = useTemplates();
  const allTemplates = allTemplatesQuery.data ?? NO_TEMPLATES;

  // Form state
  const [formData, setFormData] = useState<EdgeFormData>({
    template_id: '',
    source: null,
    target: null,
    label: '',
  });
  const propEditor = usePropertyEditor();
  const updateEdge = useUpdateEdge();
  const deleteDialog = useConfirmDialog<string>();

  const { sortField, sortDirection, toggleSort } = useSort<EdgeSort>('label');

  /**
   * One page of relationships, in the table's order. Full rows, never
   * `minimal`: the table shows each edge's timestamps, and the edit dialog
   * opens with the row's properties. Each row names its own two entities, so
   * no list of entities is loaded.
   */
  const loadPage = async (page: number) => {
    const response = await edgeApi.listPaginated(page, LIST_PAGE_SIZE, {
      withNodes: true,
      sortBy: sortField,
      sortOrder: sortDirection,
    });
    return { items: response.data ?? [], total: response.pagination?.total ?? 0 };
  };

  // CRUD hook for shared state management
  const {
    data: allEdges,
    query: edgesQuery,
    total,
    page,
    totalPages,
    setPage,
    selectedIds: selectedEdges,
    dialogOpen,
    editingEntity: editingEdge,
    handleSelectAll,
    handleSelectItem: handleSelectEdge,
    handleBulkDelete,
    confirmBulkDelete,
    cancelBulkDelete,
    bulkDeleteConfirm,
    handleCreate: openCreateDialog,
    handleEdit: openEditDialog,
    handleCloseDialog,
    reload: reloadData,
    progressDialog,
  } = useCRUDPage<Edge>({
    entityName: 'edges',
    singular: 'relationship',
    plural: 'relationships',
    load: loadPage,
    sort: { sortField, sortDirection },
  });

  const { loading, error, ready, retry } = combineLoads([
    edgesQuery,
    nodesQuery,
    edgeTemplatesQuery,
    allTemplatesQuery,
  ]);

  // Custom create: initialize form then open dialog
  const handleCreate = () => {
    setFormData({
      template_id: templates[0]?.id || '',
      source: null,
      target: null,
      label: '',
    });
    propEditor.setProperties({});
    openCreateDialog();
  };

  // Custom edit: populate form then open dialog
  const handleEdit = (edge: Edge) => {
    setFormData({
      template_id: edge.template_id,
      ...edgeEnds(edge),
      label: edge.label ?? '',
    });
    propEditor.setProperties(edge.properties || {});
    openEditDialog(edge);
  };

  const handleDelete = (id: string) => {
    deleteDialog.open(id);
  };

  const handleConfirmDelete = async () => {
    await deleteDialog.confirm(async () => {
      try {
        await edgeApi.delete(deleteDialog.data!);
        await reloadData();
      } catch (error) {
        logger.error('Failed to delete edge:', error);
        notify('Failed to delete relationship', 'error');
      }
    });
  };

  const handleSave = async () => {
    try {
      const { source, target, template_id, label } = formData;
      if (!source || !target) {
        notify('Please select both source and target entities', 'warning');
        return;
      }

      if (editingEdge) {
        await updateEdge.mutateAsync({
          id: editingEdge.id,
          edits: editsBetween(editingEdge, {
            label,
            properties: propEditor.properties,
          }),
        });
      } else {
        await edgeApi.create({
          template_id,
          source_node_id: source.id,
          target_node_id: target.id,
          label,
          properties: propEditor.properties,
        });
      }
      handleCloseDialog();
      reloadData();
    } catch (error) {
      logger.error('Failed to save edge:', error);
      notify('Failed to save relationship', 'error');
    }
  };

  if (loading) {
    return <LoadingState message="Loading relationships..." fullPage />;
  }

  return (
    <Box>
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          gap: 2,
          justifyContent: "space-between",
          alignItems: { xs: "flex-start", sm: "center" },
          mb: 3
        }}>
        <Box>
          <Typography variant="h4">Relationships</Typography>
          {ready && (
            <Typography variant="caption" color="textSecondary">
              Showing {allEdges.length} of {total} relationships
              {totalPages > 1 && ` (page ${page} of ${totalPages})`}
            </Typography>
          )}
        </Box>
        <Box
          sx={{
            display: "flex",
            flexWrap: "wrap",
            gap: 2
          }}>
          {selectedEdges.size > 0 && (
            <Button
              variant="outlined"
              color="error"
              startIcon={<DeleteSweepIcon />}
              onClick={handleBulkDelete}
            >
              Delete {selectedEdges.size} Selected
            </Button>
          )}
          <Button
            variant="outlined"
            startIcon={<AddIcon />}
            onClick={handleCreate}
            disabled={templates.length === 0 || tooFewNodes}
          >
            Create Relationship
          </Button>
        </Box>
      </Box>
      {error != null && <LoadFailed what="relationships" error={error} onRetry={retry} />}
      {!ready ? null : templates.length === 0 ? (
        <EmptyState
          message="No relationship templates available"
          secondaryMessage="Create a relationship template first before creating relationships."
          icon={<LinkIcon />}
        />
      ) : tooFewNodes ? (
        <EmptyState
          message="Need at least 2 entities"
          secondaryMessage="You need at least 2 entities to create relationships. Create some entities first."
          icon={<LinkIcon />}
        />
      ) : allEdges.length === 0 ? (
        <EmptyState
          message="No relationships yet"
          secondaryMessage="Click 'Create Relationship' to connect entities together."
          actionLabel="Create Relationship"
          onAction={handleCreate}
          icon={<LinkIcon />}
        />
      ) : (
        <EdgeTable
          edges={allEdges}
          templates={allTemplates}
          selectedEdges={selectedEdges}
          sortField={sortField}
          sortDirection={sortDirection}
          page={page}
          totalPages={totalPages}
          total={total}
          pageSize={LIST_PAGE_SIZE}
          onToggleSort={toggleSort}
          onSelectAll={handleSelectAll}
          onSelectEdge={handleSelectEdge}
          onEdit={handleEdit}
          onDelete={handleDelete}
          onNavigate={(edgeId) => navigate(`/edges/${edgeId}`)}
          onPageChange={setPage}
        />
      )}
      <EdgeFormDialog
        open={dialogOpen}
        editing={editingEdge}
        formData={formData}
        templates={templates}
        propEditor={propEditor}
        onFormChange={setFormData}
        onSave={handleSave}
        onClose={handleCloseDialog}
      />
      <ConfirmDialog
        open={deleteDialog.isOpen}
        title="Confirm Delete"
        message="Are you sure you want to delete this relationship?"
        onConfirm={handleConfirmDelete}
        onCancel={deleteDialog.close}
      />
      <ConfirmDialog
        open={bulkDeleteConfirm.open}
        title="Confirm Bulk Delete"
        message={bulkDeleteConfirm.message}
        onConfirm={confirmBulkDelete}
        onCancel={cancelBulkDelete}
      />
      {progressDialog}
    </Box>
  );
}
