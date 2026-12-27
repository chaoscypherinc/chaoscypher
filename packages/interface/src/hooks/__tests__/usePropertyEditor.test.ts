// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { usePropertyEditor } from '../usePropertyEditor';

describe('usePropertyEditor raw JSON', () => {
  it.each(['5', '"text"', '[1, 2]', 'null', '{"a": '])('does not take %s as the properties', (text) => {
    const { result } = renderHook(() => usePropertyEditor({ born: 1815 }));

    act(() => result.current.json.setText(text));

    expect(result.current.properties).toEqual({ born: 1815 });
    expect(result.current.json.error).not.toBeNull();
    // What was typed stays on screen.
    expect(result.current.json.text).toBe(text);
  });

  it('takes an object', () => {
    const { result } = renderHook(() => usePropertyEditor({ born: 1815 }));

    act(() => result.current.json.setText('{"born": 1816}'));

    expect(result.current.properties).toEqual({ born: 1816 });
    expect(result.current.json.error).toBeNull();
  });

  it('drops half-typed JSON when another item is opened', () => {
    const { result } = renderHook(() => usePropertyEditor({ born: 1815 }));

    act(() => result.current.json.setText('{"born": '));
    act(() => result.current.setProperties({ field: 'maths' }));

    expect(result.current.json.error).toBeNull();
    expect(JSON.parse(result.current.json.text)).toEqual({ field: 'maths' });
  });
});
