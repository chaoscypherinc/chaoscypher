// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Dialog for creating or editing an edge (relationship).
 *
 * Contains template selection, source/target entity autocompletes,
 * a label field, and the property editor panel.
 */

import {
  Box,
  Button,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  TextField,
  Select,
  MenuItem,
  FormControl,
  InputLabel,
} from '@mui/material';
import PropertyEditPanel from '../../components/PropertyEditPanel';
import type { Edge, EdgeEndpoint, Template } from '../../types';
import type { UsePropertyEditorReturn } from '../../hooks/usePropertyEditor';
import { EntityPicker } from './EntityPicker';

/** What the dialog edits; the properties live in the property editor. */
export interface EdgeFormData {
  template_id: string;
  source: EdgeEndpoint | null;
  target: EdgeEndpoint | null;
  label: string;
}

interface EdgeFormDialogProps {
  open: boolean;
  editing: Edge | null;
  formData: EdgeFormData;
  templates: Template[];
  propEditor: UsePropertyEditorReturn;
  onFormChange: (data: EdgeFormData) => void;
  onSave: () => void;
  onClose: () => void;
}

/** Modal dialog for creating or editing a relationship between two entities. */
export function EdgeFormDialog({
  open,
  editing,
  formData,
  templates,
  propEditor,
  onFormChange,
  onSave,
  onClose,
}: EdgeFormDialogProps) {
  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>{editing ? 'Edit Relationship' : 'Create Relationship'}</DialogTitle>
      <DialogContent>
        <Box sx={{ pt: 2 }}>
          <FormControl fullWidth sx={{ mb: 2 }}>
            <InputLabel>Template</InputLabel>
            <Select
              value={formData.template_id}
              onChange={(e) =>
                onFormChange({ ...formData, template_id: e.target.value })
              }
              disabled={!!editing}
            >
              {templates.map((template) => (
                <MenuItem key={template.id} value={template.id}>
                  {template.name}
                </MenuItem>
              ))}
            </Select>
          </FormControl>

          <EntityPicker
            label="Source Entity"
            value={formData.source}
            onChange={(source) => onFormChange({ ...formData, source })}
            disabled={!!editing}
          />

          <EntityPicker
            label="Target Entity"
            value={formData.target}
            onChange={(target) => onFormChange({ ...formData, target })}
            disabled={!!editing}
          />

          <TextField
            label="Label"
            value={formData.label}
            onChange={(e) => onFormChange({ ...formData, label: e.target.value })}
            fullWidth
            required
            helperText="Describe this relationship (e.g., 'supports', 'contradicts')"
            sx={{ mb: 2 }}
          />

          <PropertyEditPanel {...propEditor} />
        </Box>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button onClick={onSave} variant="outlined" disabled={propEditor.json.error !== null}>
          Save
        </Button>
      </DialogActions>
    </Dialog>
  );
}
