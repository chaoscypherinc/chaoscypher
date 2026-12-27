// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * The frame of a per-chunk-group chart: axes, grid, and a tooltip that follows
 * the pointer or the arrow keys. The chart draws its own marks inside it.
 *
 * Written here because the app draws only a few small charts, and a chart
 * library was a tenth of all the JavaScript it ships.
 */

import { useEffect, useRef, useState } from 'react';
import type { KeyboardEvent, PointerEvent, ReactNode } from 'react';
import { Box, useTheme } from '@mui/material';
import { niceTicks, tickLabels } from './niceTicks';

/** Where things go, in pixels. `x` takes a datum's index, `y` a value. */
export interface PlotScale {
  x: (index: number) => number;
  y: (value: number) => number;
  /** Room each datum has across, when they are spread evenly. */
  band: number;
  /** The plot's left and right edge. */
  left: number;
  right: number;
}

interface PlotFrameProps {
  /** What the chart shows, for a screen reader. */
  label: string;
  height: number;
  /** The group number of each datum, ascending. */
  groups: number[];
  /** `even`: one equal slot each. `number`: placed by group number. */
  spread: 'even' | 'number';
  yMax: number;
  yLabel: string;
  /** Put after each tick, unless the numbers are so long that they are shortened. */
  yUnit?: string;
  /** The tooltip's lines for one datum. */
  describe: (index: number) => string[];
  children: (scale: PlotScale) => ReactNode;
}

const MARGIN = { top: 10, right: 10, bottom: 34, left: 48 };
const FALLBACK_WIDTH = 400;
const MIN_LABEL_GAP = 28;
const FONT_SIZE = 10;

export function PlotFrame({ label, height, groups, spread, yMax, yLabel, yUnit = '', describe, children }: PlotFrameProps) {
  const theme = useTheme();
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(FALLBACK_WIDTH);
  const [active, setActive] = useState<number | null>(null);

  useEffect(() => {
    if (!box.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(box.current);
    return () => observer.disconnect();
  }, []);

  const left = MARGIN.left;
  const right = Math.max(left + 1, width - MARGIN.right);
  const bottom = height - MARGIN.bottom;
  const ticks = niceTicks(yMax);
  const labels = tickLabels(ticks, yUnit);
  const top = ticks[ticks.length - 1];
  const band = (right - left) / groups.length;
  const span = groups[groups.length - 1] - groups[0];
  const scale: PlotScale = {
    x: (index) =>
      spread === 'even' || span === 0
        ? left + band * (index + 0.5)
        : left + ((groups[index] - groups[0]) / span) * (right - left),
    y: (value) => bottom - (value / top) * (bottom - MARGIN.top),
    band,
    left,
    right,
  };

  // As many group numbers as fit without touching.
  const labelled: number[] = [];
  groups.forEach((_, index) => {
    const last = labelled[labelled.length - 1];
    if (last === undefined || scale.x(index) - scale.x(last) >= MIN_LABEL_GAP) labelled.push(index);
  });

  const pointAt = (event: PointerEvent<SVGSVGElement>) => {
    const at = event.clientX - event.currentTarget.getBoundingClientRect().left;
    const distance = (index: number) => Math.abs(scale.x(index) - at);
    setActive(groups.reduce((nearest, _, index) => (distance(index) < distance(nearest) ? index : nearest), 0));
  };
  const handleKeyDown = (event: KeyboardEvent) => {
    const last = groups.length - 1;
    const now = active ?? 0;
    const next = {
      ArrowLeft: Math.max(0, now - 1),
      ArrowRight: Math.min(last, now + 1),
      Home: 0,
      End: last,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    setActive(next);
  };

  // The data can shrink under a datum that is being pointed at.
  const shown = active !== null && active < groups.length ? active : null;
  const quiet = { fontSize: FONT_SIZE, fill: theme.palette.text.secondary };

  return (
    <Box ref={box} sx={{ position: 'relative', height }}>
      <svg
        width="100%"
        height={height}
        role="group"
        aria-label={label}
        tabIndex={0}
        onPointerDown={pointAt}
        onPointerMove={pointAt}
        // A finger always leaves when it is lifted; what it tapped stays until focus goes.
        onPointerLeave={(event) => event.pointerType !== 'touch' && setActive(null)}
        onFocus={() => setActive((now) => now ?? 0)}
        onKeyDown={handleKeyDown}
        onBlur={() => setActive(null)}
        style={{ display: 'block' }}
      >
        {ticks.map((tick, index) => (
          <g key={tick}>
            <line x1={left} x2={right} y1={scale.y(tick)} y2={scale.y(tick)} stroke={theme.palette.divider} strokeDasharray="3 3" />
            <text {...quiet} x={left - 6} y={scale.y(tick)} dy="0.32em" textAnchor="end">
              {labels[index]}
            </text>
          </g>
        ))}
        {labelled.map((index) => (
          <text key={index} {...quiet} x={scale.x(index)} y={bottom + 14} textAnchor="middle">
            {groups[index]}
          </text>
        ))}
        <text {...quiet} x={(left + right) / 2} y={height - 4} textAnchor="middle">
          Group
        </text>
        <text {...quiet} transform={`translate(10 ${(MARGIN.top + bottom) / 2}) rotate(-90)`} textAnchor="middle">
          {yLabel}
        </text>
        {shown !== null && (
          <line x1={scale.x(shown)} x2={scale.x(shown)} y1={MARGIN.top} y2={bottom} stroke={theme.palette.text.disabled} />
        )}
        {children(scale)}
      </svg>
      {shown !== null && (
        <Box
          role="status"
          sx={{
            position: 'absolute',
            top: MARGIN.top,
            // On the side with room.
            ...(scale.x(shown) < width / 2
              ? { left: scale.x(shown) + 10 }
              : { right: width - scale.x(shown) + 10 }),
            px: 1.25,
            py: 0.75,
            pointerEvents: 'none',
            whiteSpace: 'nowrap',
            fontSize: 12,
            bgcolor: 'background.paper',
            color: 'text.primary',
            border: 1,
            borderColor: 'divider',
            borderRadius: 0.5,
          }}
        >
          <Box sx={{ fontWeight: 500 }}>{`Group ${groups[shown]}`}</Box>
          {describe(shown).map((line) => (
            <Box key={line}>{line}</Box>
          ))}
        </Box>
      )}
    </Box>
  );
}
