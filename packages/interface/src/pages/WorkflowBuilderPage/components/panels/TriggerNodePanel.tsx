// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * TriggerNodePanel: Properties content for the start box and event triggers
 *
 * The start box (triggerNode, unifiedEntryNode) stands for a run started by
 * hand and has nothing to set. An eventTriggerNode has its trigger's settings.
 */

import React from 'react';
import {
  Box,
  Typography,
  TextField,
  Switch,
  FormControlLabel,
  Accordion,
  AccordionSummary,
  AccordionDetails,
  Select,
  MenuItem,
  FormControl,
  InputLabel,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import type { EventTriggerNodeData } from '../../types';
import { EVENT_PAYLOAD_FIELDS, EVENT_SOURCES, findEventSource } from '../../constants/eventSchemas';
import { FilterBuilder } from '../forms/FilterBuilder';
import type { jsonToFilters } from '../forms/filterTypes';
import { SchemaDisplay } from '../forms/SchemaDisplay';

interface TriggerNodePanelProps {
  /** The node type — triggerNode, unifiedEntryNode, or eventTriggerNode. */
  nodeType: string;
  /** Local copy of the node data. */
  nodeData: Record<string, unknown>;
  /** Local filter rules (separate state for in-progress edits). */
  localFilterRules: ReturnType<typeof jsonToFilters>;
  /** Update a single field in local data. */
  onChange: (field: string, value: unknown) => void;
  /** Update the filter rules. */
  onFilterChange: (rules: ReturnType<typeof jsonToFilters>) => void;
}

/** Renders the settings of the selected start box or event trigger. */
export const TriggerNodePanel: React.FC<TriggerNodePanelProps> = ({
  nodeType,
  nodeData,
  localFilterRules,
  onChange,
  onFilterChange,
}) => {
  if (nodeType !== 'eventTriggerNode') {
    return (
      <Typography variant="body2" sx={{ p: 2, color: 'text.secondary' }}>
        The workflow starts here when it is run by hand. To start it on an event, drag one from
        the triggers in the tool palette onto the canvas.
      </Typography>
    );
  }

  // Event trigger node (eventTriggerNode)
  const data = nodeData as unknown as EventTriggerNodeData;
  const knownSource = findEventSource(data.eventSource);
  return (
    <>
      {/* Basic Info */}
      <Accordion defaultExpanded disableGutters elevation={0}>
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <Typography variant="body2" sx={{
            fontWeight: 500
          }}>
            Trigger Settings
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          <TextField
            label="Name"
            value={data.name || ''}
            onChange={(e) => onChange('name', e.target.value)}
            fullWidth
            size="small"
            margin="dense"
          />
          <FormControl fullWidth size="small" margin="dense">
            <InputLabel id="trigger-event-source">Event Source</InputLabel>
            <Select
              labelId="trigger-event-source"
              value={data.eventSource || ''}
              label="Event Source"
              onChange={(e) => onChange('eventSource', e.target.value)}
            >
              {EVENT_SOURCES.map((source) => (
                <MenuItem key={source.id} value={source.id}>
                  {source.label}
                </MenuItem>
              ))}
              {data.eventSource && !knownSource && (
                <MenuItem value={data.eventSource}>{data.eventSource} (never fires)</MenuItem>
              )}
            </Select>
          </FormControl>
          <FormControlLabel
            control={
              <Switch
                checked={data.enabled ?? true}
                onChange={(e) => onChange('enabled', e.target.checked)}
                size="small"
              />
            }
            label={
              <Typography variant="body2">Enabled</Typography>
            }
            sx={{ mt: 1 }}
          />
          <TextField
            label="Priority"
            type="number"
            value={data.priority ?? 0}
            onChange={(e) => onChange('priority', parseInt(e.target.value, 10) || 0)}
            fullWidth
            size="small"
            margin="dense"
            helperText="Higher values run first"
          />
        </AccordionDetails>
      </Accordion>

      {/* Filters - Visual Builder */}
      <Accordion disableGutters elevation={0}>
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <Typography variant="body2" sx={{
            fontWeight: 500
          }}>
            Event Filters
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          <FilterBuilder
            filters={localFilterRules}
            onChange={onFilterChange}
          />
        </AccordionDetails>
      </Accordion>

      {/* Event Data Schema */}
      {knownSource && (
          <Accordion disableGutters elevation={0}>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}>
              <Typography variant="body2" sx={{
                fontWeight: 500
              }}>
                Event Data
              </Typography>
            </AccordionSummary>
            <AccordionDetails>
              <SchemaDisplay
                fields={EVENT_PAYLOAD_FIELDS}
                direction="output"
                title="Available in event payload"
              />
            </AccordionDetails>
          </Accordion>
        )}

      {/* Trigger ID display (for existing triggers) */}
      {data.triggerId && (
        <Box sx={{ px: 2, py: 1, bgcolor: 'action.hover' }}>
          <Typography variant="caption" sx={{
            color: "text.secondary"
          }}>
            Trigger ID: {data.triggerId}
          </Typography>
        </Box>
      )}
    </>
  );
};
