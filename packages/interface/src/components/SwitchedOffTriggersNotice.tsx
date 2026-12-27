// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * SwitchedOffTriggersNotice
 *
 * Shown above every page after an update switched triggers off, because
 * their workflows have steps that never ran before that release. It stays
 * until each one is switched on again or the person closes it.
 */

import { Alert, Box, Button, Link } from '@mui/material';
import { Link as RouterLink } from 'react-router';
import { useDismissSwitchedOff, useSwitchedOffTriggers } from '../services/api/useTriggers';

export default function SwitchedOffTriggersNotice() {
  const { data } = useSwitchedOffTriggers();
  const dismiss = useDismissSwitchedOff();

  if (!data?.triggers?.length) {
    return null;
  }

  const { triggers, total } = data;
  const one = total === 1;
  return (
    <Box sx={{ mb: 2 }}>
      <Alert
        severity="warning"
        variant="outlined"
        action={
          <Button
            color="inherit"
            size="small"
            disabled={dismiss.isPending}
            onClick={() => dismiss.mutate(triggers.map((t) => t.id))}
          >
            {one ? 'Leave it off' : 'Leave them off'}
          </Button>
        }
      >
        The update switched off {total} {one ? 'trigger' : 'triggers'}:{' '}
        {triggers.slice(0, 5).map((trigger, index) => (
          <span key={trigger.id}>
            {index > 0 && ', '}
            <Link
              component={RouterLink}
              to={`/automations/builder/${trigger.workflow_id}`}
              underline="always"
            >
              {trigger.name}
            </Link>
          </span>
        ))}
        {total > 5 && ` and ${total - 5} more`}. {one ? 'Its workflow has' : 'Their workflows have'}{' '}
        steps that could not run before, such as web requests and AI prompts, and now they do. Check{' '}
        {one ? 'the workflow' : 'each workflow'}, then switch {one ? 'the trigger' : 'its trigger'} on
        under{' '}
        <Link component={RouterLink} to="/automations" underline="always">
          Automations → Triggers
        </Link>
        .
      </Alert>
    </Box>
  );
}
