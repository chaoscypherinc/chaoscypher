// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useState } from 'react';
import { Autocomplete, TextField } from '@mui/material';
import { useAppConfig } from '../../contexts/useAppConfig';
import { useDebouncedValue } from '../../hooks/useDebouncedValue';
import { useNodeSearch } from '../../services/api/useNodes';
import type { EdgeEndpoint } from '../../types';
import { getApiErrorMessage } from '../../utils/errors';

interface EntityPickerProps {
  label: string;
  value: EdgeEndpoint | null;
  onChange: (entity: EdgeEndpoint | null) => void;
  disabled?: boolean;
}

/**
 * Picks one entity by name. The server searches as the person types, so the
 * graph's size does not matter; the list shows the first matches.
 */
export function EntityPicker({ label, value, onChange, disabled }: EntityPickerProps) {
  const { search_debounce_ms: debounceMs } = useAppConfig();
  // What the person typed; empty while the field shows the picked entity.
  const [typed, setTyped] = useState('');
  const text = typed.trim();
  const searched = useDebouncedValue(text, debounceMs);
  const search = useNodeSearch(searched);
  // Until the answer for this very text is in, `found` holds an earlier one's
  // matches; offering them would let Enter pick an entity not searched for.
  const waiting = text !== searched || search.isPlaceholderData;
  const found = search.data?.nodes ?? [];
  // The picked entity is always one of the options, as Autocomplete requires;
  // the list hides it while the search does not match it.
  const options =
    value && !found.some((entity) => entity.id === value.id) ? [value, ...found] : found;

  return (
    <Autocomplete
      options={options}
      filterOptions={() => (waiting ? [] : text ? found : options)}
      getOptionLabel={(entity) => entity.label}
      getOptionKey={(entity) => entity.id}
      isOptionEqualToValue={(option, picked) => option.id === picked.id}
      value={value}
      onChange={(_, entity) => onChange(entity)}
      onInputChange={(_, input, reason) => setTyped(reason === 'input' ? input : '')}
      loading={waiting || search.isFetching}
      noOptionsText="No entity has that in its name"
      disabled={disabled}
      sx={{ mb: 2 }}
      renderInput={(params) => (
        <TextField
          {...params}
          label={label}
          required
          error={search.isError}
          helperText={
            search.isError ? `Could not load entities: ${getApiErrorMessage(search.error)}` : undefined
          }
        />
      )}
    />
  );
}
