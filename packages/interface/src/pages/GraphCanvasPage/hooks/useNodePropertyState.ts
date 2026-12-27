// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Node property state management hook.
 *
 * Shows the selected node with the person's unsaved edits on top, and loads
 * the template for the property field definitions.
 */

import { useState, useCallback } from 'react';
import type { GraphNodeData } from '../types';
import { isSyntheticNode } from '../types';
import type { Edits } from '../../../services/api/edits';
import { useTemplate } from '../../../services/api/useTemplates';
import { useNode } from '../../../services/api/useNodes';
import type { Template } from '../../../types';

interface UseNodePropertyStateReturn {
  /** Current node title in the editor. */
  nodeTitle: string;
  /** Setter for the node title. */
  setNodeTitle: (title: string) => void;
  /** Current node properties in the editor. */
  nodeProperties: Record<string, unknown>;
  /** Update a single property by name. */
  handlePropertyChange: (propName: string, value: unknown) => void;
  /** Current node tags in the editor. */
  nodeTags: string[];
  /** Replace the full tags array. */
  setNodeTags: (tags: string[]) => void;
  /** New tag input value. */
  newTag: string;
  /** Setter for new tag input. */
  setNewTag: (tag: string) => void;
  /** Add the current newTag to nodeTags. */
  handleAddTag: () => void;
  /** Remove a tag by value. */
  handleDeleteTag: (tag: string) => void;
  /** Whether the editor has unsaved changes. */
  hasChanges: boolean;
  /** What the person changed and has not saved. */
  edits: Edits;
  /** Drop the edits of a node that were saved; ones made since then stay. */
  markSaved: (nodeId: string, sent: Edits) => void;
  /** Loaded template for the current node, or null. */
  template: Template | null;
  /** Whether the template is currently loading. */
  loadingTemplate: boolean;
}

/** The unsaved edits of one node, kept apart from the data they change. */
interface NodeDraft {
  nodeId: string | null;
  title?: string;
  properties: Record<string, unknown>;
  tags?: string[];
}

/**
 * Hook that manages all editable state for a selected graph node.
 *
 * The node's data arrives twice (the canvas's minimal copy, then the full
 * node) and can be refetched at any time, so edits are never written into it:
 * they live in a draft laid over whatever data there is. Selecting another
 * node drops the draft.
 *
 * @param selectedNodeData - The currently selected node's data, or null.
 */
export function useNodePropertyState(
  selectedNodeData: GraphNodeData | null,
): UseNodePropertyStateReturn {
  const selectedId = selectedNodeData?.nodeId ?? null;
  const [stored, setDraft] = useState<NodeDraft>({ nodeId: selectedId, properties: {} });
  const [newTag, setNewTag] = useState('');
  const draft = stored.nodeId === selectedId ? stored : { nodeId: selectedId, properties: {} };
  if (draft !== stored) setDraft(draft);

  // A synthetic node (source root, Unresolved hub) is no API node: fetch nothing for it.
  const realNode =
    selectedNodeData && !isSyntheticNode(selectedNodeData.nodeId) ? selectedNodeData : null;
  const { data: templateData, isFetching: loadingTemplate } = useTemplate(realNode?.templateId);
  const { data: fetched } = useNode(realNode?.nodeId);
  const template: Template | null = templateData ?? null;

  // The canvas payload is minimal: the full node wins where it has something.
  const fullNode = fetched?.id === realNode?.nodeId ? fetched : undefined;
  const savedTitle = fullNode?.title || fullNode?.label || selectedNodeData?.title || '';
  const savedProperties =
    fullNode?.properties && Object.keys(fullNode.properties).length > 0
      ? fullNode.properties
      : (selectedNodeData?.content ?? {});
  const savedTags = fullNode?.tags?.length ? fullNode.tags : (selectedNodeData?.tags ?? []);
  const nodeTags = draft.tags ?? savedTags;

  const setNodeTitle = useCallback(
    (title: string) => setDraft((prev) => ({ ...prev, title })),
    [],
  );

  const handlePropertyChange = useCallback((propName: string, value: unknown) => {
    setDraft((prev) => ({ ...prev, properties: { ...prev.properties, [propName]: value } }));
  }, []);

  const setNodeTags = useCallback(
    (tags: string[]) => setDraft((prev) => ({ ...prev, tags })),
    [],
  );

  const handleAddTag = () => {
    const tag = newTag.trim();
    if (tag && !nodeTags.includes(tag)) {
      setNodeTags([...nodeTags, tag]);
      setNewTag('');
    }
  };

  const handleDeleteTag = (tagToDelete: string) =>
    setNodeTags(nodeTags.filter((tag) => tag !== tagToDelete));

  const markSaved = useCallback((nodeId: string, sent: Edits) => {
    setDraft((prev) => {
      if (prev.nodeId !== nodeId) return prev;
      const properties = Object.fromEntries(
        Object.entries(prev.properties).filter(
          ([key, value]) => !(sent.properties && key in sent.properties) || sent.properties[key] !== value,
        ),
      );
      return { nodeId, properties, title: prev.title === sent.label ? undefined : prev.title };
    });
  }, []);

  const edits: Edits = {};
  if (draft.title !== undefined) edits.label = draft.title;
  if (Object.keys(draft.properties).length > 0) edits.properties = draft.properties;

  return {
    nodeTitle: draft.title ?? savedTitle,
    setNodeTitle,
    nodeProperties: { ...savedProperties, ...draft.properties },
    handlePropertyChange,
    nodeTags,
    setNodeTags,
    newTag,
    setNewTag,
    handleAddTag,
    handleDeleteTag,
    hasChanges: Object.keys(edits).length > 0 || draft.tags !== undefined,
    edits,
    markSaved,
    template,
    loadingTemplate,
  };
}
