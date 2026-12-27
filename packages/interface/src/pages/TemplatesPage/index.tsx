// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useState } from 'react';
import { useNavigate } from 'react-router';
import { logger } from '../../utils/logger';
import {
  Box,
  Typography,
  Button,
  Alert,
  FormControlLabel,
  Switch,
} from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import DeleteSweepIcon from '@mui/icons-material/DeleteSweep';
import { templateApi } from '../../services/api/templates';
import { saveTemplateEdits } from '../../services/api/templateEdits';
import type { ElementKind, Template } from '../../types';
import type { PropertyDefinition } from '../../components/PropertyEditor';
import { useCRUDPage, LIST_PAGE_SIZE } from '../../hooks/useCRUDPage';
import { LoadingState } from '../../components/LoadingState';
import { LoadFailed } from '../../components/LoadFailed';
import { filterNonSystemTemplates } from '../../constants/templates';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import ConfirmDialog from '../../components/ConfirmDialog';
import { getApiErrorMessage, isTemplateInUseError } from '../../utils/errors';
import GhostPagination from '../../components/GhostPagination';
import { TemplateTable } from './TemplateTable';
import { TemplateFormDialog } from './TemplateFormDialog';
import type { TemplateFormData } from './TemplateFormDialog';
import { combineLoads } from '../../utils/loadState';

async function loadTemplates() {
  const items = await templateApi.list();
  return { items, total: items.length };
}

export default function TemplatesPage() {
  const navigate = useNavigate();

  // Additional state not managed by useCRUDPage
  const [error, setError] = useState<string | null>(null);
  const [showSystemTemplates, setShowSystemTemplates] = useState(false);
  const [formData, setFormData] = useState<TemplateFormData>({
    name: '',
    description: '',
    template_type: 'node',
    properties: [],
    icon: null,
    color: null,
  });
  const deleteDialog = useConfirmDialog<Template>();
  const [confirmForceDelete, setConfirmForceDelete] = useState<{ open: boolean; template?: Template; message: string }>({ open: false, message: '' });

  const {
    data: templates,
    loaded,
    query,
    total,
    page,
    totalPages,
    setPage,
    selectedIds: selectedTemplates,
    dialogOpen,
    editingEntity: editingTemplate,
    handleSelectAll,
    handleSelectItem: handleSelectTemplate,
    handleBulkDelete: performBulkDelete,
    confirmBulkDelete,
    cancelBulkDelete,
    bulkDeleteConfirm,
    handleCreate: openCreateDialog,
    handleEdit: openEditDialog,
    handleCloseDialog,
    reload,
    progressDialog,
  } = useCRUDPage<Template>({
    entityName: 'templates',
    singular: 'template',
    plural: 'templates',
    load: loadTemplates,
    // Infrastructure templates (workflow, lens, workflow_step) are never
    // shown; the built-in knowledge templates are, when the switch is on.
    rowsToShow: (all) =>
      filterNonSystemTemplates(all).filter((template) => showSystemTemplates || !template.is_system),
    canSelect: (template) => !template.is_system,
  });
  const selectableCount = templates.filter((template) => !template.is_system).length;
  const { loading, error: loadError, ready, retry } = combineLoads([query]);

  // Custom create handler with form initialization
  const handleCreate = () => {
    setFormData({
      name: '',
      description: '',
      template_type: 'node',
      properties: [],
      icon: null,
      color: null,
    });
    setError(null);
    openCreateDialog();
  };

  // Custom edit handler with form initialization and system template check
  const handleEdit = (template: Template) => {
    if (template.is_system) {
      setError('System templates cannot be edited');
      return;
    }

    setFormData({
      name: template.name,
      description: template.description || '',
      template_type: template.template_type as ElementKind,
      properties: template.properties as PropertyDefinition[],
      icon: template.icon || null,
      color: template.color || null,
    });
    setError(null);
    openEditDialog(template);
  };

  const handleDelete = (template: Template) => {
    if (template.is_system) {
      setError('System templates cannot be deleted');
      return;
    }
    deleteDialog.open(template);
  };

  const handleConfirmDelete = async () => {
    const template = deleteDialog.data;
    if (!template) return;

    await deleteDialog.confirm(async () => {
      try {
        await templateApi.delete(template.id);
        await reload();
        setError(null);
      } catch (error) {
        logger.error('Failed to delete template:', error);
        const errorMessage = getApiErrorMessage(error);

        // 409 TEMPLATE_IN_USE: offer force delete (matched on status + code,
        // not the reworded human-readable message)
        if (isTemplateInUseError(error)) {
          setConfirmForceDelete({
            open: true,
            template,
            message: `${errorMessage}\n\nWould you like to FORCE DELETE this template?\n\nWARNING: This will also delete all items using this template!`,
          });
        } else {
          setError(errorMessage);
        }
      }
    });
  };

  const handleConfirmForceDelete = async () => {
    const template = confirmForceDelete.template;
    setConfirmForceDelete({ open: false, message: '' });
    if (!template) return;

    try {
      await templateApi.delete(template.id, true); // force=true
      await reload();
      setError(null);
    } catch (forceError) {
      logger.error('Failed to force delete template:', forceError);
      setError(getApiErrorMessage(forceError));
    }
  };

  const handleSave = async () => {
    try {
      if (!formData.name.trim()) {
        setError('Template name is required');
        return;
      }

      // Validate: prevent use of reserved "system_" prefix
      const nameLower = formData.name.toLowerCase();
      if (nameLower.startsWith('system_') || nameLower.startsWith('system ')) {
        setError('Template names cannot start with "system_" or "system " - this prefix is reserved for system templates');
        return;
      }

      if (editingTemplate) {
        await saveTemplateEdits(editingTemplate, formData);
      } else {
        await templateApi.create({
          name: formData.name,
          description: formData.description,
          template_type: formData.template_type,
          properties: formData.properties,
          icon: formData.icon,
          color: formData.color,
        });
      }

      handleCloseDialog();
      await reload();
      setError(null);
    } catch (error) {
      logger.error('Failed to save template:', error);
      setError(getApiErrorMessage(error));
    }
  };

  if (loading) {
    return <LoadingState message="Loading templates..." fullPage />;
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
        <Typography variant="h4">Templates</Typography>
        <Box
          sx={{
            display: "flex",
            flexWrap: "wrap",
            gap: 2
          }}>
          {selectedTemplates.size > 0 && (
            <Button
              variant="outlined"
              color="error"
              startIcon={<DeleteSweepIcon />}
              onClick={performBulkDelete}
            >
              Delete {selectedTemplates.size} Selected
            </Button>
          )}
          <Button variant="outlined" startIcon={<AddIcon />} onClick={handleCreate}>
            Create Template
          </Button>
        </Box>
      </Box>
      {loadError != null && <LoadFailed what="templates" error={loadError} onRetry={retry} />}
      {error && (
        <Alert severity="error" onClose={() => setError(null)} sx={{ mb: 2 }}>
          {error}
        </Alert>
      )}
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          gap: 2,
          justifyContent: "space-between",
          alignItems: { xs: "flex-start", sm: "center" },
          mb: 2
        }}>
        <Box>
          <Typography color="textSecondary">
            Templates define the structure of items and links in your knowledge graph.
          </Typography>
          {ready && (
            <Typography variant="caption" color="textSecondary">
              Showing {total} of {loaded.length} templates
            </Typography>
          )}
        </Box>
        <FormControlLabel
          control={
            <Switch
              checked={showSystemTemplates}
              onChange={(e) => setShowSystemTemplates(e.target.checked)}
            />
          }
          label="Show system templates"
        />
      </Box>
      {ready && <TemplateTable
        templates={templates}
        selectableCount={selectableCount}
        selectedTemplates={selectedTemplates}
        showSystemTemplates={showSystemTemplates}
        onSelectAll={handleSelectAll}
        onSelectTemplate={handleSelectTemplate}
        onEdit={handleEdit}
        onDelete={handleDelete}
        onNavigate={(path) => navigate(path)}
      />}
      {/* Pagination Controls */}
      {totalPages > 1 && (
        <Box
          sx={{
            display: "flex",
            justifyContent: "center",
            mt: 3
          }}>
          <GhostPagination
            page={page}
            totalPages={totalPages}
            total={total}
            pageSize={LIST_PAGE_SIZE}
            onPageChange={setPage}
          />
        </Box>
      )}
      <TemplateFormDialog
        open={dialogOpen}
        editing={editingTemplate}
        formData={formData}
        onFormChange={setFormData}
        onSave={handleSave}
        onClose={handleCloseDialog}
      />
      <ConfirmDialog
        open={deleteDialog.isOpen}
        title="Confirm Delete"
        message={deleteDialog.data ? `Are you sure you want to delete template "${deleteDialog.data.name}"?` : ''}
        onConfirm={handleConfirmDelete}
        onCancel={deleteDialog.close}
      />
      <ConfirmDialog
        open={confirmForceDelete.open}
        title="Force Delete Template"
        message={confirmForceDelete.message}
        confirmLabel="Force Delete"
        onConfirm={handleConfirmForceDelete}
        onCancel={() => setConfirmForceDelete({ open: false, message: '' })}
      />
      <ConfirmDialog
        open={bulkDeleteConfirm.open}
        title="Confirm Bulk Delete"
        message={bulkDeleteConfirm.message}
        onConfirm={confirmBulkDelete}
        onCancel={cancelBulkDelete}
      />
      {/* Bulk Operation Progress Dialog */}
      {progressDialog}
    </Box>
  );
}
