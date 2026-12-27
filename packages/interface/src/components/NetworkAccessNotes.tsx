// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * What an answer about network access means, and what the container's published port adds.
 *
 * Shared by the setup's account step and the network access settings, so both say the same.
 */

import type { ReactNode } from 'react';
import { Alert, Box, Typography } from '@mui/material';
import type { AccessHint } from '../services/api/settings';
import type { NetworkAccess } from '../types/settings';

export const NETWORK_ACCESS_LABEL = 'Let other computers on my home network reach this installation';

/** Plain sentences: what each state of the box means. */
export function NetworkAccessMeaning({ id }: { id?: string }) {
  return (
    <Typography id={id} component="div" variant="body2" sx={{ color: 'text.secondary', ml: 4 }}>
      Not ticked: only the computer Chaos Cypher runs on can open it.
      <br />
      Ticked: other computers can open it too, and need your username and password. If this
      computer has a public internet address, that includes the internet.
    </Typography>
  );
}

function Command({ children }: { children: string }) {
  return (
    <Box
      component="code"
      sx={{ display: 'block', my: 0.5, fontFamily: 'monospace', overflowWrap: 'anywhere' }}
    >
      {children}
    </Box>
  );
}

function StartAgain({ children, bind }: { children: ReactNode; bind: string }) {
  return (
    <>
      {children}
      <Typography variant="body2" sx={{ mt: 1 }}>
        With Compose: set <code>CHAOSCYPHER_BIND={bind}</code> in the <code>.env</code> file. Keep
        your own port numbers. Your data stays in its volume.
      </Typography>
    </>
  );
}

interface PublishedPortNoteProps {
  access: NetworkAccess;
  hint: AccessHint | undefined;
}

/** Shown when the published port and the answer do not fit together. */
export function PublishedPortNote({ access, hint }: PublishedPortNoteProps) {
  if (!hint?.in_container || access === 'unanswered') return null;
  const closed = hint.published_on === 'this_computer';
  if (access === 'home_network') {
    if (!closed) return null;
    return (
      <Alert severity="info" role="status">
        Other computers cannot get in yet: the container&apos;s port is open to this computer only.
        <StartAgain bind="0.0.0.0">
          <Typography variant="body2" sx={{ mt: 1 }}>
            Start the container again and change two things in the command. In place of
          </Typography>
          <Command>-p 127.0.0.1:80:80 -p 127.0.0.1:443:443</Command>
          write
          <Command>-p 80:80 -p 443:443</Command>
          and leave out
          <Command>-e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1</Command>
        </StartAgain>
      </Alert>
    );
  }
  if (closed) return null;
  return (
    <Alert severity="warning" role="status">
      {hint.published_on === 'network'
        ? "The container's port is open to your network."
        : 'The start command does not say where the port is published. Without an address in -p it is open to your network.'}{' '}
      Chaos Cypher refuses other computers where it can recognise them, but in a container it
      cannot always.
      <StartAgain bind="127.0.0.1">
        <Typography variant="body2" sx={{ mt: 1 }}>
          To close the port, start the container again and change two things in the command. In
          place of
        </Typography>
        <Command>-p 80:80 -p 443:443</Command>
        write
        <Command>-p 127.0.0.1:80:80 -p 127.0.0.1:443:443</Command>
        and add
        <Command>-e CHAOSCYPHER_PUBLISHED_ON=127.0.0.1</Command>
      </StartAgain>
    </Alert>
  );
}

export const LOSE_ACCESS_TITLE = 'You will lock out this device';
export const LOSE_ACCESS_MESSAGE =
  'After this you cannot open Chaos Cypher from here any more. To let this device in again, ' +
  'change it on the computer Chaos Cypher runs on: under Settings, ' +
  'General, Network access, or in a terminal with "cc-cortex network-access home-network" in the ' +
  'container or "chaoscypher network-access home-network" without one.';
