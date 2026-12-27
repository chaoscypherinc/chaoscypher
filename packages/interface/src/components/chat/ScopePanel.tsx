// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useState } from 'react';
import {
  Drawer,
  Box,
  Typography,
  IconButton,
  List,
  ListItem,
  ListItemText,
  Button,
  Divider,
  TextField,
  InputAdornment,
  CircularProgress,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import RemoveIcon from '@mui/icons-material/Delete';
import AddIcon from '@mui/icons-material/Add';
import SearchIcon from '@mui/icons-material/Search';
import ClearScopeIcon from '@mui/icons-material/FilterListOff';
import { useDebouncedValue } from '../../hooks/useDebouncedValue';
import { useSourceSummaries, useSourcesByIds } from '../../services/api/useSources';
import { parseServerTime } from '../../utils/formatters';

/** Candidates shown per search; the server searches the whole source set. */
const CANDIDATE_PAGE_SIZE = 100;
const SEARCH_DEBOUNCE_MS = 300;

interface ScopePanelProps {
  open: boolean;
  onClose: () => void;
  sourceIds: string[];
  onUpdateScope: (sourceIds: string[]) => Promise<void>;
  onClearScope: () => Promise<void>;
}

/**
 * Slide-out panel for viewing and managing the source scope of a chat.
 * Shows scoped sources with remove buttons, and a search to add more.
 */
export default function ScopePanel({
  open,
  onClose,
  sourceIds,
  onUpdateScope,
  onClearScope,
}: ScopePanelProps) {
  const [search, setSearch] = useState('');
  const debouncedSearch = useDebouncedValue(search, SEARCH_DEBOUNCE_MS);

  // Scoped sources: parallel, through the shared ['source', id] cache.
  const { sources, isLoading: loading } = useSourcesByIds(sourceIds, open);

  // Candidates: the search runs on the server, so a source past the first
  // page is still found; the page's total says when the list is partial.
  const candidates = useSourceSummaries(CANDIDATE_PAGE_SIZE, {
    enabled: open,
    search: debouncedSearch,
  });
  const loadingAll = candidates.isPending && candidates.fetchStatus !== 'idle';
  const allSources = candidates.data?.data ?? [];
  const totalSources = candidates.data?.pagination.total ?? allSources.length;
  const partial = totalSources > allSources.length;
  const searched = debouncedSearch.trim() !== '';

  // Exclude already-scoped, sort by newest
  const availableSources = allSources
    .filter((s) => !sourceIds.includes(s.id))
    .sort((a, b) => parseServerTime(b.created_at).getTime() - parseServerTime(a.created_at).getTime());

  // Why the list is empty; it never contradicts the "first N of M" line, which
  // shows only beside sources that can be added.
  let emptyText: string;
  if (candidates.isError) {
    emptyText = 'Could not load sources';
  } else if (allSources.length === 0) {
    emptyText = searched ? 'No matching sources' : 'No sources available';
  } else if (partial) {
    emptyText = `The first ${allSources.length} of ${totalSources} are already added — type to find the others`;
  } else {
    emptyText = searched ? 'All matching sources already added' : 'All sources already added';
  }

  const handleRemove = async (removeId: string) => {
    const newIds = sourceIds.filter((id) => id !== removeId);
    if (newIds.length === 0) {
      await onClearScope();
    } else {
      await onUpdateScope(newIds);
    }
  };

  const handleAdd = async (addId: string) => {
    const newIds = [...sourceIds, addId];
    await onUpdateScope(newIds);
  };

  const handleClearAll = async () => {
    await onClearScope();
    onClose();
  };

  return (
    <Drawer
      anchor="right"
      open={open}
      onClose={onClose}
      slotProps={{
        paper: { sx: { width: 360, display: 'flex', flexDirection: 'column' } },
      }}
    >
      <Box sx={{ p: 2, display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexShrink: 0 }}>
        <Typography variant="h6" sx={{
          fontWeight: 600
        }}>Source Scope</Typography>
        <IconButton aria-label="Close" onClick={onClose} size="small">
          <CloseIcon />
        </IconButton>
      </Box>
      <Divider />
      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', p: 4 }}>
          <CircularProgress size={24} />
        </Box>
      ) : sourceIds.length === 0 ? (
        <Box sx={{ p: 3, textAlign: 'center' }}>
          <Typography variant="body2" sx={{
            color: "text.secondary"
          }}>
            No source scope set. This chat can access all sources.
          </Typography>
        </Box>
      ) : (
        <>
          {/* Scoped sources list */}
          <List sx={{ py: 0 }}>
            {sources.map((source) => (
              <ListItem
                key={source.id}
                secondaryAction={
                  <IconButton
                    aria-label="Remove source from scope"
                    edge="end"
                    size="small"
                    onClick={() => handleRemove(source.id)}
                    color="error"
                  >
                    <RemoveIcon fontSize="small" />
                  </IconButton>
                }
              >
                <ListItemText
                  primary={
                    <Typography variant="body2" noWrap>
                      {source.title || source.filename}
                    </Typography>
                  }
                  secondary={
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>
                      {source.file_type?.toUpperCase()} {source.filename !== source.title ? `- ${source.filename}` : ''}
                    </Typography>
                  }
                />
              </ListItem>
            ))}
          </List>

          <Divider />

          {/* Clear scope button */}
          <Box sx={{ p: 1.5 }}>
            <Button
              fullWidth
              size="small"
              color="warning"
              startIcon={<ClearScopeIcon />}
              onClick={handleClearAll}
            >
              Clear Scope
            </Button>
          </Box>
        </>
      )}
      <Divider />
      {/* Add sources */}
      <Box sx={{ p: 1.5, display: 'flex', flexDirection: 'column', minHeight: 0, flexGrow: 1 }}>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>Add Sources</Typography>
        <TextField
          fullWidth
          size="small"
          placeholder="Filter sources..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          slotProps={{
            input: {
              startAdornment: (
                <InputAdornment position="start">
                  <SearchIcon fontSize="small" />
                </InputAdornment>
              ),
            },
          }}
        />
        {loadingAll ? (
          <Box sx={{ display: 'flex', justifyContent: 'center', p: 2 }}>
            <CircularProgress size={20} />
          </Box>
        ) : (
          <List sx={{ py: 0.5, overflowY: 'auto', flexGrow: 1 }}>
            {availableSources.map((source) => (
              <ListItem key={source.id} disablePadding>
                <Button
                  fullWidth
                  size="small"
                  startIcon={<AddIcon fontSize="small" />}
                  onClick={() => handleAdd(source.id)}
                  sx={{ justifyContent: 'flex-start', textTransform: 'none', px: 2 }}
                >
                  <Typography variant="body2" noWrap>
                    {source.title || source.filename}
                  </Typography>
                </Button>
              </ListItem>
            ))}
            {partial && availableSources.length > 0 && (
              <Typography
                variant="caption"
                sx={{ color: 'text.secondary', px: 2, py: 1, display: 'block' }}
              >
                Showing the first {allSources.length} of {totalSources} —{' '}
                {searched ? 'type more to narrow the list' : 'type to search them all'}
              </Typography>
            )}
            {!candidates.isPlaceholderData && availableSources.length === 0 && (
              <Typography
                variant="caption"
                sx={{
                  color: "text.secondary",
                  px: 2,
                  py: 1,
                  display: 'block'
                }}>
                {emptyText}
              </Typography>
            )}
          </List>
        )}
      </Box>
    </Drawer>
  );
}
