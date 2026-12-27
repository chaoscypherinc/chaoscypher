// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { useCallback, useState } from 'react';
import { isJsonObject, useJsonDraft, type JsonDraft } from './useJsonDraft';

export interface UsePropertyEditorReturn {
  /** Current properties bag. */
  properties: Record<string, unknown>;
  /** Current value of the "new property name" input. */
  newPropertyKey: string;
  /** Setter for the new-property-name input. */
  setNewPropertyKey: (key: string) => void;
  /** Active tab index (0 = Properties, 1 = Raw JSON). */
  activeTab: number;
  /** Switch between Properties and Raw JSON tabs. */
  setActiveTab: (tab: number) => void;
  /** Immutably set `properties[key] = value`. */
  handlePropertyChange: (key: string, value: unknown) => void;
  /** Add a new property using the current `newPropertyKey` (empty string value). */
  handleAddProperty: () => void;
  /** Immutably remove `properties[key]`. */
  handleRemoveProperty: (key: string) => void;
  /** The bag as text. While `json.error` is set the text is not the bag: do not save. */
  json: JsonDraft;
  /** Replace the entire properties bag (e.g. when switching edit targets), and drop any JSON being typed. */
  setProperties: (props: Record<string, unknown>) => void;
}

/**
 * State and handlers for editing a `Record<string, unknown>` properties bag
 * via a tabbed Properties / Raw JSON panel.
 *
 * Used by CRUD page dialogs (NodesPage, EdgesPage, etc.) where the properties
 * editor owns its own state rather than receiving it externally.
 */
export function usePropertyEditor(
  initialProperties: Record<string, unknown> = {},
): UsePropertyEditorReturn {
  const [properties, setBag] = useState<Record<string, unknown>>(initialProperties);
  const [newPropertyKey, setNewPropertyKey] = useState('');
  const [activeTab, showTab] = useState(0);
  const json = useJsonDraft<Record<string, unknown>>({
    value: properties,
    onChange: setBag,
    check: isJsonObject,
  });

  const handlePropertyChange = useCallback((key: string, value: unknown) => {
    setBag((prev) => ({ ...prev, [key]: value }));
  }, []);

  const handleAddProperty = useCallback(() => {
    if (!newPropertyKey.trim()) return;
    setBag((prev) => ({ ...prev, [newPropertyKey]: '' }));
    setNewPropertyKey('');
  }, [newPropertyKey]);

  const handleRemoveProperty = useCallback((key: string) => {
    setBag((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }, []);

  const setActiveTab = (tab: number) => {
    json.leave();
    showTab(tab);
  };

  const setProperties = (props: Record<string, unknown>) => {
    json.discard();
    setBag(props);
  };

  return {
    properties,
    newPropertyKey,
    setNewPropertyKey,
    activeTab,
    setActiveTab,
    handlePropertyChange,
    handleAddProperty,
    handleRemoveProperty,
    json,
    setProperties,
  };
}
