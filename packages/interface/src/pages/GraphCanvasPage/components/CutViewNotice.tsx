// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * CutViewNotice: Says that the canvas holds only part of a larger graph.
 */

import React from 'react';
import { Alert } from '@mui/material';
import { formatNumber } from '../../../utils/formatters';

interface CutViewNoticeProps {
  /** How many nodes and edges the canvas holds; null when nothing was left out. */
  cutTo: { nodes: number; edges: number } | null;
}

export const CutViewNotice: React.FC<CutViewNoticeProps> = ({ cutTo }) => {
  if (!cutTo) return null;
  return (
    <Alert
      severity="info"
      sx={{
        position: 'absolute',
        bottom: 24,
        left: '50%',
        transform: 'translateX(-50%)',
        zIndex: 10,
      }}
    >
      Not the whole graph: {formatNumber(cutTo.nodes)} entities and {formatNumber(cutTo.edges)}{' '}
      relationships are shown. Filter by source to see the rest.
    </Alert>
  );
};
