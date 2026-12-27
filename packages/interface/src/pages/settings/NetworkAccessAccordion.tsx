// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * NetworkAccessAccordion — who may reach this installation, and the names it answers to.
 *
 * The same question as in the setup. The backend reads the answer on every request, so a
 * saved change works at once; the save asks first when it would lock this device out. An
 * installation from before the question keeps its old switch until an answer is chosen.
 */

import {
  Accordion,
  AccordionSummary,
  AccordionDetails,
  Autocomplete,
  Box,
  Button,
  Checkbox,
  Chip,
  FormControlLabel,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import LanIcon from '@mui/icons-material/Lan';
import {
  NETWORK_ACCESS_LABEL,
  NetworkAccessMeaning,
  PublishedPortNote,
} from '../../components/NetworkAccessNotes';
import { useAccessHint } from '../../services/api/useSetup';
import type { Settings } from '../../types';
import type { NetworkAccess } from '../../types/settings';
import { accordionSummarySx, accentAccordionSx } from '../../theme/settings';
import { ACCENT_COLORS } from '../../theme/accentStyles';
import { ghostButtonSx, ghostSwitchSx } from '../../theme/ghostStyles';

interface NetworkAccessAccordionProps {
  settings: Settings;
  setSettings: (settings: Settings) => void;
}

const STATE_LABEL: Record<NetworkAccess, string> = {
  this_computer: 'Only this computer',
  home_network: 'Home network',
  unanswered: 'Not chosen yet',
};

/** An address needs no entry in the list of names. */
const isAddress = (host: string) => /^[\d.]+$/.test(host) || host.includes(':');

export default function NetworkAccessAccordion({
  settings,
  setSettings,
}: NetworkAccessAccordionProps) {
  const { data: hint } = useAccessHint();
  // Without the section nothing is known, and a made-up one must never be saved.
  const sec = settings.security;
  if (!sec) return null;

  const setExternal = (value: boolean) =>
    setSettings({
      ...settings,
      security: { ...sec, allow_external_access: value },
    });

  const choose = (access: Exclude<NetworkAccess, 'unanswered'>) => {
    // The name this browser uses stays allowed, or the answer would shut it out.
    const name = hint?.request_host;
    const add =
      access === 'home_network' && name && !isAddress(name) && !sec.allowed_hosts.includes(name);
    setSettings({
      ...settings,
      security: {
        network_access: access,
        // The old switch lets every name in; an answer takes its place.
        allow_external_access: false,
        allowed_hosts: add ? [...sec.allowed_hosts, name] : sec.allowed_hosts,
      },
    });
  };

  const setHosts = (hosts: string[]) =>
    setSettings({
      ...settings,
      security: { ...sec, allowed_hosts: hosts },
    });

  return (
    <Accordion sx={accentAccordionSx('domain')}>
      <AccordionSummary
        expandIcon={<ExpandMoreIcon sx={{ color: ACCENT_COLORS.domain }} />}
        sx={accordionSummarySx}
      >
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flex: 1, mr: 2 }}>
          <LanIcon sx={{ fontSize: 18, color: ACCENT_COLORS.domain }} />
          <Typography variant="subtitle2" sx={{ fontWeight: 'medium' }}>
            Network access
          </Typography>
          <Chip
            size="small"
            label={STATE_LABEL[sec.network_access]}
            color={sec.network_access === 'home_network' ? 'warning' : 'default'}
            variant="outlined"
            sx={{ height: 20, fontSize: '0.7rem' }}
          />
        </Box>
      </AccordionSummary>
      <AccordionDetails>
        {sec.network_access === 'unanswered' ? (
          <Box sx={{ mb: 2 }}>
            <Typography variant="body2" sx={{ mb: 1 }}>
              This installation is from before the setup asked who may reach it, and works as
              before. Choose one of the two to change that:
            </Typography>
            <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, mb: 2 }}>
              <Button
                variant="outlined"
                size="small"
                sx={ghostButtonSx(ACCENT_COLORS.domain)}
                onClick={() => choose('this_computer')}
              >
                Only this computer
              </Button>
              <Button
                variant="outlined"
                size="small"
                sx={ghostButtonSx(ACCENT_COLORS.domain)}
                onClick={() => choose('home_network')}
              >
                My home network too
              </Button>
            </Box>
            <FormControlLabel
              control={
                <Switch
                  checked={sec.allow_external_access}
                  onChange={(e) => setExternal(e.target.checked)}
                  sx={ghostSwitchSx}
                />
              }
              label="Answer to any name"
            />
            <Typography variant="body2" sx={{ color: 'text.secondary', ml: 6, mt: -0.5 }}>
              Off, Chaos Cypher answers only to the names below. That does not keep other computers
              out. On, a web page you visit could reach it through your browser (DNS rebinding).
            </Typography>
          </Box>
        ) : (
          <Box sx={{ mb: 2 }}>
            <FormControlLabel
              control={
                <Checkbox
                  checked={sec.network_access === 'home_network'}
                  onChange={(e) => choose(e.target.checked ? 'home_network' : 'this_computer')}
                  slotProps={{ input: { 'aria-describedby': 'network-access-settings-meaning' } }}
                />
              }
              label={NETWORK_ACCESS_LABEL}
            />
            <NetworkAccessMeaning id="network-access-settings-meaning" />
          </Box>
        )}
        <PublishedPortNote access={sec.network_access} hint={hint} />
        {hint?.in_container === false && sec.network_access !== 'unanswered' && (
          <Typography variant="body2" sx={{ color: 'text.secondary', mb: 2 }}>
            The server opens or closes its port to the network when it is started again.
          </Typography>
        )}

        <Box sx={{ mt: 2 }}>
          <Typography variant="body2" sx={{ mb: 1, fontWeight: 500 }}>
            Names Chaos Cypher answers to
          </Typography>
          <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', mb: 1 }}>
            {sec.allow_external_access
              ? 'Not used while it answers to any name.'
              : sec.network_access === 'home_network'
                ? 'Add a name you type in the browser, for example nas.lan. An address such as 192.168.1.20 needs no entry.'
                : 'A name or an address you type in the browser.'}
          </Typography>
          <Autocomplete<string, true, false, true>
            multiple
            freeSolo
            options={[]}
            value={sec.allowed_hosts}
            onChange={(_, value) => setHosts(value)}
            renderValue={(value, getItemProps) =>
              value.map((host, index) => {
                const { key, ...itemProps } = getItemProps({ index });
                return <Chip key={key} label={host} size="small" {...itemProps} />;
              })
            }
            renderInput={(params) => (
              <TextField
                {...params}
                placeholder="Add a name (e.g. nas.lan)"
                variant="outlined"
                size="small"
              />
            )}
          />
        </Box>
      </AccordionDetails>
    </Accordion>
  );
}
