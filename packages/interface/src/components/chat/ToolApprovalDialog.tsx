// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Tool approval dialog.
 *
 * Rendered when the chat stream emits a `tool_approval_required` SSE event.
 * The backend is blocked for up to 5 minutes waiting for the user to
 * Approve or Reject the tool call. ESC / backdrop close is disabled — the
 * user must make an explicit decision so the stream doesn't silently hang.
 *
 * The model wrote the name and the arguments, so nothing in them may stay out
 * of sight: hidden characters show as escapes, lines wrap, and a call too long
 * for the dialog can be approved only once its end was reached.
 *
 * Props are narrow on purpose: this component does not know about the
 * chat stream or the approval queue. The parent wires the POST back to
 * `/chats/{id}/tool_decision` via `chatApi.decideTool`.
 */

import { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Typography,
} from '@mui/material';
import ToolIcon from '@mui/icons-material/Build';
import WriteIcon from '@mui/icons-material/Edit';
import { ChatTheme } from '../../theme/chatTheme';
import { ChaosCypherPalette } from '../../theme/palette';
import { ghostDialogPaperSx, ghostButtonSx, ghostCancelBtnSx } from '../../theme/ghostStyles';
import { formatNumber } from '../../utils/formatters';
import { visibleJson, visibleText } from '../../utils/visibleText';

/** Pixels short of the end that still count as the end (zoom gives fractions). */
const END_TOLERANCE_PX = 4;

/**
 * How long a new question takes no approval. The next one can appear under the
 * pointer, and a double click meant for the last must not answer it.
 */
const SETTLE_MS = 600;

/** What the model wrote: every space kept, wrapped anywhere, laid out left to right. */
const modelTextSx = {
  whiteSpace: 'pre-wrap',
  overflowWrap: 'anywhere',
  fontFamily: 'monospace',
  direction: 'ltr',
  unicodeBidi: 'isolate',
} as const;

interface ToolApprovalDialogProps {
  /** Whether the dialog is visible. */
  open: boolean;
  /** ID of the question the backend is waiting on. */
  approvalId: string;
  /** Tool name being requested. */
  toolName: string;
  /** Parsed arguments the LLM wants to pass. */
  arguments: Record<string, unknown>;
  /**
   * Callback fired when the user picks a decision. Must resolve once the
   * backend has acknowledged so the dialog stays open (with a spinner)
   * during the round-trip. The parent then takes this question away; the
   * dialog never closes itself, or it could take the next one along.
   */
  onDecide: (decision: 'approve' | 'reject') => Promise<void>;
}

/**
 * Heuristic for whether a tool name looks mutating. The backend has the
 * authoritative `mutating_tools` list — this is purely for iconography.
 */
const WRITE_TOOL_PREFIXES = [
  'create_',
  'update_',
  'delete_',
  'add_',
  'remove_',
  'finalize_',
  'submit_',
];

function looksMutating(toolName: string): boolean {
  return WRITE_TOOL_PREFIXES.some((prefix) => toolName.startsWith(prefix));
}

/** How much there is to read, for a call that does not fit the dialog. */
function amountText(count: number, characters: number): string {
  const noun = count === 1 ? 'argument' : 'arguments';
  return `Long call: ${formatNumber(count)} ${noun}, ${formatNumber(characters)} characters. Scroll to the end to approve.`;
}

/** One question. Keyed by its id: the next one starts unread, focus on Reject. */
export default function ToolApprovalDialog(props: ToolApprovalDialogProps) {
  return <ApprovalQuestion key={props.approvalId} {...props} />;
}

function ApprovalQuestion({
  open,
  approvalId,
  toolName,
  arguments: args,
  onDecide,
}: ToolApprovalDialogProps) {
  const [deciding, setDeciding] = useState<'approve' | 'reject' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [endReached, setEndReached] = useState(false);
  const [settled, setSettled] = useState(false);
  const canApprove = endReached && settled;
  const mutating = looksMutating(toolName);
  const shownName = visibleText(toolName);
  const shownArgs = visibleJson(args);

  useEffect(() => {
    const timer = setTimeout(() => setSettled(true), SETTLE_MS);
    return () => clearTimeout(timer);
  }, []);

  const noteIfAtEnd = (element: HTMLElement) => {
    const below = element.scrollHeight - element.scrollTop - element.clientHeight;
    if (below <= END_TOLERANCE_PX) setEndReached(true);
  };

  // A call that fits is at its end from the start, or once the window grows.
  const watchCall = useCallback((element: HTMLElement | null) => {
    if (!element) return undefined;
    noteIfAtEnd(element);
    const observer = new ResizeObserver(() => noteIfAtEnd(element));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const handleDecide = async (decision: 'approve' | 'reject') => {
    if (deciding || (decision === 'approve' && !canApprove)) return;
    setError(null);
    setDeciding(decision);
    try {
      await onDecide(decision);
    } catch (err) {
      // Surface the failure but keep the dialog open so the user can retry.
      // The backend stream is still blocked on us, so closing now would
      // leave it hanging until the 5-minute timeout.
      setError(err instanceof Error ? err.message : 'Failed to record decision. Please try again.');
    } finally {
      setDeciding(null);
    }
  };

  return (
    <Dialog
      open={open}
      // No onClose: backdrop and ESC do nothing. The user must explicitly
      // Approve/Reject so the server-side stream isn't left hanging.
      maxWidth="sm"
      fullWidth
      slotProps={{ paper: { sx: ghostDialogPaperSx } }}
      // Data attribute for test / debug targeting
      data-approval-id={approvalId}
    >
      <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 1.5 }}>
        {mutating ? (
          <WriteIcon sx={{ color: ChaosCypherPalette.warning }} />
        ) : (
          <ToolIcon sx={{ color: ChaosCypherPalette.primary }} />
        )}
        {mutating ? 'Approve tool call (writes data)' : 'Approve tool call'}
      </DialogTitle>
      {/* The name is in here too: a very long one must not push the buttons away. */}
      <DialogContent
        dividers
        ref={watchCall}
        onScroll={(event) => noteIfAtEnd(event.currentTarget)}
        role="region"
        aria-label="Tool call"
        tabIndex={0}
      >
        <Typography variant="body2" sx={{ mb: 1, color: 'text.secondary' }}>
          The assistant wants to call{' '}
          <Box component="strong" sx={modelTextSx}>
            {shownName}
          </Box>{' '}
          with the following arguments:
        </Typography>
        <Box
          component="pre"
          sx={{
            ...modelTextSx,
            m: 0,
            p: 1.5,
            fontSize: '0.8rem',
            backgroundColor: ChatTheme.tools.outputBg,
            borderRadius: 1,
          }}
        >
          {shownArgs}
        </Box>
        <Typography
          variant="caption"
          sx={{
            display: 'block',
            mt: 2,
            color: 'text.secondary',
            fontStyle: 'italic',
          }}
        >
          You&apos;ll be asked again if the assistant proposes more mutating tool calls.
          Change this default in Settings &rarr; Models.
        </Typography>
      </DialogContent>
      {!endReached && (
        <Typography role="status" variant="body2" sx={{ px: 3, pt: 1.5 }}>
          {amountText(Object.keys(args).length, shownName.length + shownArgs.length)}
        </Typography>
      )}
      {error && (
        <Alert severity="error" sx={{ mx: 3, mt: 1.5 }}>
          {error}
        </Alert>
      )}
      <DialogActions>
        <Button
          autoFocus
          onClick={() => handleDecide('reject')}
          disabled={deciding !== null}
          startIcon={deciding === 'reject' ? <CircularProgress size={16} /> : null}
          sx={ghostCancelBtnSx}
        >
          Reject
        </Button>
        <Button
          onClick={() => handleDecide('approve')}
          disabled={deciding !== null || !canApprove}
          variant="outlined"
          startIcon={deciding === 'approve' ? <CircularProgress size={16} /> : null}
          sx={ghostButtonSx(mutating ? ChaosCypherPalette.warning : ChaosCypherPalette.primary)}
        >
          Approve
        </Button>
      </DialogActions>
    </Dialog>
  );
}
