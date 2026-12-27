// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { Alert, Button } from '@mui/material';
import { ghostErrorAlertSx } from '../theme/ghostStyles';
import { getApiErrorMessage } from '../utils/errors';

interface LoadFailedProps {
  /** What could not be loaded, as it reads after "Could not load" ("entities"). */
  what: string;
  error: unknown;
  onRetry: () => void;
}

/** A load that failed: why, and another try. Never show an empty state in its place. */
export function LoadFailed({ what, error, onRetry }: LoadFailedProps) {
  return (
    <Alert
      severity="error"
      sx={{ ...ghostErrorAlertSx, mb: 2 }}
      action={
        <Button color="inherit" size="small" onClick={onRetry}>
          Try again
        </Button>
      }
    >
      Could not load {what}: {getApiErrorMessage(error)}
    </Alert>
  );
}
