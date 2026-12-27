// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Table view for listing entity (node) rows with sorting and pagination.
 *
 * Renders the full table including header sort controls, row selection
 * checkboxes, template icons, stat columns, and action buttons. The rows come
 * in the server's order: a page is cut from the whole sorted list.
 */

import {
  Box,
  Typography,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  IconButton,
  Checkbox,
  Tooltip,
  TableSortLabel,
} from '@mui/material';
import DeleteIcon from '@mui/icons-material/Delete';
import EditIcon from '@mui/icons-material/Edit';
import VisibilityIcon from '@mui/icons-material/Visibility';
import TemplateIcon from '../../components/TemplateIcon';
import { InfoTooltip } from '../../components/InfoTooltip';
import { NodeFlagChips } from '../../components/NodeFlagChips';
import GhostPagination from '../../components/GhostPagination';
import { rowActionSx } from '../../theme/ghostStyles';
import type { NodeSort } from '../../services/api/nodes';
import type { Node, Template } from '../../types';
import { parseServerTime } from '../../utils/formatters';

/** Render edge count with directional tooltip. */
function formatEdgeCount(node: Node) {
  const total = node.edge_count ?? 0;
  const incoming = node.incoming_edge_count ?? 0;
  const outgoing = node.outgoing_edge_count ?? 0;
  return (
    <Tooltip title={`${incoming} incoming, ${outgoing} outgoing`}>
      <span>{total}</span>
    </Tooltip>
  );
}

interface NodeTableProps {
  nodes: Node[];
  templates: Template[];
  selectedNodes: Set<string>;
  sortField: NodeSort;
  sortDirection: 'asc' | 'desc';
  onToggleSort: (field: NodeSort) => void;
  page: number;
  totalPages: number;
  total: number;
  pageSize: number;
  onSelectAll: () => void;
  onSelectNode: (id: string) => void;
  onViewDetail: (id: string) => void;
  onEdit: (node: Node) => void;
  onDelete: (id: string) => void;
  onNavigate: (path: string) => void;
  onPageChange: (page: number) => void;
}

/** Paginated table of entity rows with sorting and bulk selection. */
export function NodeTable({
  nodes,
  templates,
  selectedNodes,
  sortField,
  sortDirection,
  onToggleSort,
  page,
  totalPages,
  total,
  pageSize,
  onSelectAll,
  onSelectNode,
  onViewDetail,
  onEdit,
  onDelete,
  onNavigate,
  onPageChange,
}: NodeTableProps) {
  return (
    <>
      <TableContainer component={Paper} sx={{ maxWidth: '100%', overflowX: 'auto' }}>
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell padding="checkbox">
                <Checkbox
                  indeterminate={selectedNodes.size > 0 && selectedNodes.size < nodes.length}
                  checked={nodes.length > 0 && selectedNodes.size === nodes.length}
                  onChange={onSelectAll}
                />
              </TableCell>
              <TableCell>
                <TableSortLabel
                  active={sortField === 'label'}
                  direction={sortField === 'label' ? sortDirection : 'asc'}
                  onClick={() => onToggleSort('label')}
                >
                  Label
                </TableSortLabel>
              </TableCell>
              <TableCell sx={{ display: { xs: 'none', md: 'table-cell' } }}>
                <TableSortLabel
                  active={sortField === 'template'}
                  direction={sortField === 'template' ? sortDirection : 'asc'}
                  onClick={() => onToggleSort('template')}
                >
                  Template
                </TableSortLabel>
              </TableCell>
              <TableCell align="center" sx={{ display: { xs: 'none', sm: 'table-cell' } }}>
                <TableSortLabel
                  active={sortField === 'edge_count'}
                  direction={sortField === 'edge_count' ? sortDirection : 'asc'}
                  onClick={() => onToggleSort('edge_count')}
                >
                  Edges
                </TableSortLabel>
              </TableCell>
              <TableCell align="center" sx={{ display: { xs: 'none', lg: 'table-cell' } }}>
                <TableSortLabel
                  active={sortField === 'relationship_type_count'}
                  direction={sortField === 'relationship_type_count' ? sortDirection : 'asc'}
                  onClick={() => onToggleSort('relationship_type_count')}
                >
                  Rel Types
                </TableSortLabel>
              </TableCell>
              <TableCell align="center" sx={{ display: { xs: 'none', lg: 'table-cell' } }}>
                <TableSortLabel
                  active={sortField === 'property_count'}
                  direction={sortField === 'property_count' ? sortDirection : 'asc'}
                  onClick={() => onToggleSort('property_count')}
                >
                  Props
                </TableSortLabel>
              </TableCell>
              <TableCell align="right">Actions</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {nodes.map((node) => (
              <TableRow
                key={node.id}
                hover
                selected={selectedNodes.has(node.id)}
                onClick={(e) => {
                  if ((e.target as HTMLElement).closest('button') ||
                      (e.target as HTMLElement).closest('[type="checkbox"]')) {
                    return;
                  }
                  onNavigate(`/nodes/${node.id}`);
                }}
                sx={{ cursor: 'pointer' }}
              >
                <TableCell padding="checkbox" onClick={(e) => e.stopPropagation()}>
                  <Checkbox
                    checked={selectedNodes.has(node.id)}
                    onChange={() => onSelectNode(node.id)}
                  />
                </TableCell>
                <TableCell sx={{ maxWidth: { xs: 150, sm: 250, md: 'none' } }}>
                  <Tooltip
                    title={
                      <InfoTooltip items={[
                        { label: 'ID', value: node.id, sx: { fontFamily: 'monospace', mb: 0.5 } },
                        { label: 'Created', value: parseServerTime(node.created_at).toLocaleString() },
                        { label: 'Updated', value: parseServerTime(node.updated_at).toLocaleString() },
                        ...(node.source_id
                          ? [{ label: 'Source', value: 'Has source document', sx: { color: 'primary.main' } }]
                          : []),
                        ...(node.position
                          ? [{ label: 'Position', value: `(${node.position.x.toFixed(0)}, ${node.position.y.toFixed(0)})` }]
                          : []),
                      ]} />
                    }
                    arrow
                    placement="right"
                  >
                    <Typography
                      variant="body2"
                      noWrap
                      sx={{ textOverflow: 'ellipsis', overflow: 'hidden' }}
                    >
                      {node.label}
                    </Typography>
                  </Tooltip>
                  <NodeFlagChips properties={node.properties} />
                </TableCell>
                <TableCell sx={{ display: { xs: 'none', md: 'table-cell' } }}>
                  {(() => {
                    const tpl = templates.find(t => t.id === node.template_id);
                    return (
                      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75, minWidth: 0 }}>
                        <TemplateIcon
                          template={tpl}
                          fallbackTemplateId={node.template_id}
                          size={16}
                          containerSize={16}
                        />
                        <Typography
                          variant="body2"
                          noWrap
                          sx={{ color: 'text.primary', minWidth: 0, textOverflow: 'ellipsis', overflow: 'hidden' }}
                        >
                          {tpl?.name || node.template_id}
                        </Typography>
                      </Box>
                    );
                  })()}
                </TableCell>
                <TableCell align="center" sx={{ display: { xs: 'none', sm: 'table-cell' } }}>
                  {formatEdgeCount(node)}
                </TableCell>
                <TableCell align="center" sx={{ display: { xs: 'none', lg: 'table-cell' } }}>
                  {node.relationship_type_count ?? 0}
                </TableCell>
                <TableCell align="center" sx={{ display: { xs: 'none', lg: 'table-cell' } }}>
                  {Object.keys(node.properties || {}).length}
                </TableCell>
                <TableCell align="right" onClick={(e) => e.stopPropagation()}>
                  <IconButton
                    aria-label="View node details"
                    size="small"
                    onClick={() => onViewDetail(node.id)}
                    sx={rowActionSx('primary.main')}
                  >
                    <VisibilityIcon />
                  </IconButton>
                  <IconButton
                    aria-label="Edit node"
                    size="small"
                    onClick={() => onEdit(node)}
                    sx={rowActionSx('primary.main')}
                  >
                    <EditIcon />
                  </IconButton>
                  <IconButton
                    aria-label="Delete node"
                    size="small"
                    onClick={() => onDelete(node.id)}
                    sx={rowActionSx('error.main')}
                  >
                    <DeleteIcon />
                  </IconButton>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
      <GhostPagination
        page={page}
        totalPages={totalPages}
        total={total}
        pageSize={pageSize}
        onPageChange={onPageChange}
      />
    </>
  );
}
