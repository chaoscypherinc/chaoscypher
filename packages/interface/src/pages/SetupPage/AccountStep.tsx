// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * AccountStep — creates the account, with the answer who may reach the installation.
 *
 * Both go in one request, so there is never an account without an answer. A browser that is
 * not known to be on the same computer is asked for the setup code from the server's log.
 */

import { useState, type FormEvent } from 'react';
import {
  Box,
  TextField,
  Button,
  Alert,
  CircularProgress,
  InputAdornment,
  IconButton,
  Typography,
  FormControlLabel,
  Checkbox,
} from '@mui/material';
import VisibilityIcon from '@mui/icons-material/Visibility';
import VisibilityOffIcon from '@mui/icons-material/VisibilityOff';
import { authApi } from '../../services/api/auth';
import { useAccessHint, useSetupCodeNeeded } from '../../services/api/useSetup';
import ConfirmDialog from '../../components/ConfirmDialog';
import {
  LOSE_ACCESS_MESSAGE,
  LOSE_ACCESS_TITLE,
  NETWORK_ACCESS_LABEL,
  NetworkAccessMeaning,
  PublishedPortNote,
} from '../../components/NetworkAccessNotes';
import { useAuth } from '../../contexts/useAuth';
import { ghostButtonSx } from '../../theme/ghostStyles';
import { ChaosCypherPalette } from '../../theme/palette';
import { getApiErrorCode, getApiErrorMessage } from '../../utils/errors';
import { forgetSetupCode, setupCodeFromAddress } from '../../utils/setupCode';

const MIN_USERNAME_LEN = 3;
const MIN_PASSWORD_LEN = 8;

interface AccountStepProps {
  /** Called once the credential is created and the cookie is live. */
  onComplete: () => void;
}

export default function AccountStep({ onComplete }: AccountStepProps) {
  const { completeSetup } = useAuth();

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  // Never ticked by itself, also not for a person who came over the network.
  const [othersMayReach, setOthersMayReach] = useState(false);
  const [setupCode, setSetupCode] = useState(setupCodeFromAddress);
  const [codeAskedFor, setCodeAskedFor] = useState(false);
  const [confirmLosingAccess, setConfirmLosingAccess] = useState(false);
  const [lostAccess, setLostAccess] = useState(false);

  const { data: accessHint } = useAccessHint();
  const { data: codeNeeded } = useSetupCodeNeeded();
  const showCode = codeNeeded === true || codeAskedFor;
  const access = othersMayReach ? 'home_network' : 'this_computer';
  const wouldLoseAccess = !othersMayReach && accessHint?.would_lose_access === true;

  const trimmedUsername = username.trim();
  const usernameValid = trimmedUsername.length >= MIN_USERNAME_LEN;
  const passwordValid = password.length >= MIN_PASSWORD_LEN;
  const passwordsMatch = password.length > 0 && password === confirmPassword;
  const formValid =
    usernameValid && passwordValid && passwordsMatch && (!showCode || setupCode.trim() !== '');

  const showMismatch = confirmPassword.length > 0 && !passwordsMatch;

  const createAccount = async (acceptLosingAccess: boolean) => {
    setConfirmLosingAccess(false);
    setError(null);
    setSubmitting(true);
    try {
      await authApi.setup({
        username: trimmedUsername,
        password,
        network_access: access,
        ...(showCode && { setup_code: setupCode.trim() }),
        ...(acceptLosingAccess && { accept_losing_access: true }),
      });
      forgetSetupCode();
      if (acceptLosingAccess) {
        // From here on this browser is refused, so there is no next step.
        setLostAccess(true);
        return;
      }
      await completeSetup();
      onComplete();
    } catch (err) {
      const code = getApiErrorCode(err);
      if (code === 'WOULD_LOSE_ACCESS') {
        setConfirmLosingAccess(true);
        return;
      }
      if (code === 'SETUP_CODE_NEEDED' || code === 'SETUP_CODE_WRONG') setCodeAskedFor(true);
      setError(getApiErrorMessage(err) || 'Setup failed. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!formValid || submitting) return;
    if (wouldLoseAccess) {
      setConfirmLosingAccess(true);
      return;
    }
    void createAccount(false);
  };

  if (lostAccess) {
    return (
      <Alert severity="success" role="status">
        The account is created. Only the computer Chaos Cypher runs on can open it now. Go on with
        the setup there: open <strong>http://localhost</strong> in its browser, with the port you
        chose if it is another one, and sign in.
      </Alert>
    );
  }

  return (
    <Box
      component="form"
      onSubmit={handleSubmit}
      sx={{ display: 'flex', flexDirection: 'column', gap: 2.5 }}
    >
      {error && (
        <Alert severity="error" onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      <TextField
        label="Username"
        variant="outlined"
        value={username}
        onChange={(e) => setUsername(e.target.value)}
        fullWidth
        required
        autoFocus
        autoComplete="username"
        helperText={`At least ${MIN_USERNAME_LEN} characters`}
        error={trimmedUsername.length > 0 && !usernameValid}
      />
      <TextField
        label="Password"
        variant="outlined"
        type={showPassword ? 'text' : 'password'}
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        fullWidth
        required
        autoComplete="new-password"
        helperText={`At least ${MIN_PASSWORD_LEN} characters`}
        error={password.length > 0 && !passwordValid}
        slotProps={{
          input: {
            endAdornment: (
              <InputAdornment position="end">
                <IconButton
                  onClick={() => setShowPassword((v) => !v)}
                  edge="end"
                  size="small"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  tabIndex={-1}
                >
                  {showPassword ? <VisibilityOffIcon /> : <VisibilityIcon />}
                </IconButton>
              </InputAdornment>
            ),
          },
        }}
      />
      <TextField
        label="Confirm Password"
        variant="outlined"
        type={showPassword ? 'text' : 'password'}
        value={confirmPassword}
        onChange={(e) => setConfirmPassword(e.target.value)}
        fullWidth
        required
        autoComplete="new-password"
        error={showMismatch}
        helperText={showMismatch ? "Passwords don't match" : ' '}
      />

      {showCode && (
        <TextField
          label="Setup code"
          variant="outlined"
          value={setupCode}
          onChange={(e) => setSetupCode(e.target.value)}
          fullWidth
          required
          autoComplete="off"
          slotProps={{ htmlInput: { spellCheck: false, autoCapitalize: 'characters' } }}
          helperText={
            'It is in the log of the container (docker logs chaoscypher) or in the terminal the ' +
            'server runs in. It makes sure that nobody else on the network creates your account.'
          }
        />
      )}

      <Box sx={{ mt: 1, display: 'flex', flexDirection: 'column', gap: 1.5 }}>
        <Box>
          <FormControlLabel
            control={
              <Checkbox
                checked={othersMayReach}
                onChange={(e) => setOthersMayReach(e.target.checked)}
                slotProps={{ input: { 'aria-describedby': 'network-access-meaning' } }}
              />
            }
            label={NETWORK_ACCESS_LABEL}
          />
          <NetworkAccessMeaning id="network-access-meaning" />
          <Typography variant="body2" sx={{ color: 'text.secondary', ml: 4, mt: 0.5 }}>
            You can change this later in the settings.
          </Typography>
        </Box>
        {wouldLoseAccess && (
          <Alert severity="warning" role="status">
            You are on another device than Chaos Cypher. If you leave the box unticked, you cannot
            open it from here any more.
          </Alert>
        )}
        <PublishedPortNote access={access} hint={accessHint} />
      </Box>

      <Button
        type="submit"
        variant="outlined"
        size="large"
        fullWidth
        disabled={!formValid || submitting}
        sx={ghostButtonSx(ChaosCypherPalette.primary)}
      >
        {submitting ? <CircularProgress size={24} color="inherit" /> : 'Create Account'}
      </Button>

      <ConfirmDialog
        open={confirmLosingAccess}
        title={LOSE_ACCESS_TITLE}
        message={LOSE_ACCESS_MESSAGE}
        confirmLabel="Lock out this device"
        confirmColor="warning"
        onConfirm={() => void createAccount(true)}
        onCancel={() => setConfirmLosingAccess(false)}
      />
    </Box>
  );
}
