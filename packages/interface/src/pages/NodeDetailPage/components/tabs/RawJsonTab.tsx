// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { Box, TextField, Typography } from '@mui/material';
import type { JsonDraft } from '../../../../hooks/useJsonDraft';
import { ghostInputSx } from '../../../../theme/ghostStyles';

interface RawJsonTabProps {
  editing: boolean;
  /** The properties as text. The page holds it, so it outlives a tab change. */
  json: JsonDraft;
}

/**
 * "Raw JSON" tab for NodeDetailPage: JSON editor for the properties bag.
 */
export default function RawJsonTab({ editing, json }: RawJsonTabProps) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Typography variant="subtitle2" gutterBottom>
        Properties (JSON)
      </Typography>
      <TextField
        multiline
        rows={12}
        value={json.text}
        onChange={(e) => json.setText(e.target.value)}
        error={json.error !== null}
        helperText={json.error}
        fullWidth
        disabled={!editing}
        placeholder="{}"
        sx={{ fontFamily: 'monospace', ...ghostInputSx }}
      />
    </Box>
  );
}
