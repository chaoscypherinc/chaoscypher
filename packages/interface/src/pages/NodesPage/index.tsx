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
import InventoryIcon from '@mui/icons-material/Inventory';
import { nodeApi, type NodeSort } from '../../services/api/nodes';
import { editsBetween } from '../../services/api/edits';
import { useUpdateNode } from '../../services/api/useNodes';
import { useTemplates } from '../../services/api/useTemplates';
import type { Node, NodeCreateRequest } from '../../types';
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
import { NodeTable } from './NodeTable';
import { NodeFormDialog } from './NodeFormDialog';
import { combineLoads } from '../../utils/loadState';
import { logger } from '../../utils/logger';

export default function NodesPage() {
  const navigate = useNavigate();
  const { notify } = useNotification();
  const { sortField, sortDirection, toggleSort } = useSort<NodeSort>('label');

  /** One page of the entities a person or a source put in the graph, in the table's order. */
  const loadPage = async (page: number) => {
    const response = await nodeApi.listPaginated(page, LIST_PAGE_SIZE, {
      includeStats: true,
      includeSystem: false,
      sortBy: sortField,
      sortOrder: sortDirection,
    });
    return { items: response.data ?? [], total: response.pagination?.total ?? 0 };
  };

  const templatesQuery = useTemplates('node');
  const templates = filterNonSystemTemplates(templatesQuery.data ?? []);

  // Form state
  const [formData, setFormData] = useState<Partial<NodeCreateRequest>>({
    template_id: '',
    label: '',
    properties: {},
  });
  const propEditor = usePropertyEditor(formData.properties || {});
  const updateNode = useUpdateNode();
  const deleteDialog = useConfirmDialog<string>();

  // CRUD hook for shared state management
  const {
    data: allNodes,
    query: nodesQuery,
    total,
    page,
    totalPages,
    setPage,
    selectedIds: selectedNodes,
    dialogOpen,
    editingEntity: editingNode,
    handleSelectAll,
    handleSelectItem: handleSelectNode,
    handleBulkDelete,
    confirmBulkDelete,
    cancelBulkDelete,
    bulkDeleteConfirm,
    handleCreate: openCreateDialog,
    handleEdit: openEditDialog,
    handleCloseDialog,
    reload: reloadData,
    progressDialog,
  } = useCRUDPage<Node>({
    entityName: 'nodes',
    singular: 'entity',
    plural: 'entities',
    load: loadPage,
    sort: { sortField, sortDirection },
  });

  const { loading, error, ready, retry } = combineLoads([nodesQuery, templatesQuery]);

  // Custom create: initialize form then open dialog
  const handleCreate = () => {
    setFormData({
      template_id: templates[0]?.id || '',
      label: '',
      properties: {},
    });
    propEditor.setProperties({});
    openCreateDialog();
  };

  // Custom edit: populate form then open dialog
  const handleEdit = (node: Node) => {
    setFormData({
      template_id: node.template_id,
      label: node.label,
      properties: node.properties,
    });
    propEditor.setProperties(node.properties || {});
    openEditDialog(node);
  };

  const handleDelete = (id: string) => {
    deleteDialog.open(id);
  };

  const handleConfirmDelete = async () => {
    await deleteDialog.confirm(async () => {
      try {
        await nodeApi.delete(deleteDialog.data!);
        await reloadData();
      } catch (error) {
        logger.error('Failed to delete node:', error);
        notify('Failed to delete entity', 'error');
      }
    });
  };

  const handleSave = async () => {
    try {
      if (editingNode) {
        await updateNode.mutateAsync({
          id: editingNode.id,
          edits: editsBetween(editingNode, {
            label: formData.label,
            properties: propEditor.properties,
          }),
        });
      } else {
        await nodeApi.create({ ...formData, properties: propEditor.properties } as NodeCreateRequest);
      }
      handleCloseDialog();
      reloadData();
    } catch (error) {
      logger.error('Failed to save node:', error);
      notify('Failed to save entity', 'error');
    }
  };

  if (loading) {
    return <LoadingState message="Loading entities..." fullPage />;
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
          <Typography variant="h4">Entities</Typography>
          {ready && (
            <Typography variant="caption" color="textSecondary">
              Showing {allNodes.length} of {total} entities
            </Typography>
          )}
        </Box>
        <Box
          sx={{
            display: "flex",
            flexWrap: "wrap",
            gap: 2
          }}>
          {selectedNodes.size > 0 && (
            <Button
              variant="outlined"
              color="error"
              startIcon={<DeleteSweepIcon />}
              onClick={handleBulkDelete}
            >
              Delete {selectedNodes.size} Selected
            </Button>
          )}
          <Button
            variant="outlined"
            startIcon={<AddIcon />}
            onClick={handleCreate}
            disabled={templates.length === 0}
          >
            Create Entity
          </Button>
        </Box>
      </Box>
      {error != null && <LoadFailed what="entities" error={error} onRetry={retry} />}
      {!ready ? null : templates.length === 0 ? (
        <EmptyState
          message="No templates available"
          secondaryMessage="Create an entity template first before creating entities."
          icon={<InventoryIcon />}
        />
      ) : allNodes.length === 0 && total === 0 ? (
        <EmptyState
          message="No entities yet"
          secondaryMessage="Get started by creating your first entity."
          actionLabel="Create Entity"
          onAction={handleCreate}
          icon={<InventoryIcon />}
        />
      ) : (
        <NodeTable
          nodes={allNodes}
          templates={templates}
          selectedNodes={selectedNodes}
          sortField={sortField}
          sortDirection={sortDirection}
          onToggleSort={toggleSort}
          page={page}
          totalPages={totalPages}
          total={total}
          pageSize={LIST_PAGE_SIZE}
          onSelectAll={handleSelectAll}
          onSelectNode={handleSelectNode}
          onViewDetail={(id) => navigate(`/nodes/${id}`)}
          onEdit={handleEdit}
          onDelete={handleDelete}
          onNavigate={(path) => navigate(path)}
          onPageChange={setPage}
        />
      )}
      <NodeFormDialog
        open={dialogOpen}
        editing={editingNode}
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
        message="Are you sure you want to delete this entity?"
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
