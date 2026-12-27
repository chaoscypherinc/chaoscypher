// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Quick replies to an answer that asks or proposes something.
 *
 * Each button sends an ordinary chat message. They are not the tool approval
 * (`ToolApprovalDialog`), so they carry neither its words nor a tick.
 */

import { Box, Button } from '@mui/material';
import { ghostButtonSx } from '../../../theme/ghostStyles';
import { ChaosCypherPalette } from '../../../theme/palette';

const QUICK_REPLIES = [
  { label: 'Reply yes', reply: 'Yes, please proceed.', color: ChaosCypherPalette.success },
  { label: 'Reply no', reply: 'No, please stop.', color: ChaosCypherPalette.error },
];

interface QuickActionsProps {
  /** Callback invoked with the quick action response text. */
  onQuickAction: (response: string) => void;
}

export default function QuickActions({ onQuickAction }: QuickActionsProps) {
  return (
    <Box sx={{ mt: 2, display: 'flex', gap: 1, flexWrap: 'wrap' }}>
      {QUICK_REPLIES.map(({ label, reply, color }) => (
        <Button
          key={label}
          size="small"
          variant="outlined"
          aria-label={`${label}. Sends: ${reply}`}
          onClick={() => onQuickAction(reply)}
          sx={{ ...ghostButtonSx(color), textTransform: 'none' }}
        >
          {label}
        </Button>
      ))}
    </Box>
  );
}
