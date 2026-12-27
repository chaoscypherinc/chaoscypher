// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Extraction Results Chart: what each chunk group gave, as one stacked bar
 * (invalid relationships at the bottom, then entities, then relationships).
 */

import { Typography, Box, useTheme } from '@mui/material';
import type { ExtractionChartTask, ExtractionTaskStats } from '../../../../types';
import { ChaosCypherPalette } from '../../../../theme/palette';
import { PlotFrame } from './PlotFrame';

const LEGEND_HEIGHT = 20;
const CORNER = 2;

/** A box, its top corners rounded by up to `corner`. */
function barPath(left: number, right: number, top: number, bottom: number, corner: number): string {
  const r = Math.min(corner, (right - left) / 2, bottom - top);
  return `M${left} ${bottom}V${top + r}Q${left} ${top} ${left + r} ${top}H${right - r}Q${right} ${top} ${right} ${top + r}V${bottom}Z`;
}

interface EntityDensityChartProps {
  chartTasks: ExtractionChartTask[];
  stats?: ExtractionTaskStats | null;
  height?: number;
}

export function EntityDensityChart({ chartTasks, stats: _stats, height = 250 }: EntityDensityChartProps) {
  const theme = useTheme();

  const data = chartTasks.map((t) => ({
    group: t.chunk_index + 1,
    invalid: t.invalid_relationship_count || 0,
    entities: t.entity_count,
    relationships: t.relationship_count,
  }));

  if (data.length === 0) {
    return (
      <Box sx={{ height: 140, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography sx={{ color: 'text.secondary', fontSize: '0.75rem' }}>
          No extraction data available yet
        </Typography>
      </Box>
    );
  }

  // Bottom to top.
  const layers = [
    { key: 'invalid', name: 'Invalid', color: theme.palette.error.main },
    { key: 'entities', name: 'Entities', color: theme.palette.primary.main },
    { key: 'relationships', name: 'Relationships', color: ChaosCypherPalette.accent },
  ] as const;

  return (
    <Box sx={{ height }}>
      <Box sx={{ display: 'flex', justifyContent: 'center', gap: 1.5, height: LEGEND_HEIGHT, fontSize: 10 }}>
        {layers.map(({ key, name, color }) => (
          <Box key={key} sx={{ display: 'flex', alignItems: 'center', gap: 0.5, color }}>
            <Box sx={{ width: 10, height: 10, bgcolor: color }} />
            {name}
          </Box>
        ))}
      </Box>
      <PlotFrame
        label="Entities and relationships per chunk group"
        height={height - LEGEND_HEIGHT}
        groups={data.map((d) => d.group)}
        spread="even"
        yMax={Math.max(...data.map((d) => d.invalid + d.entities + d.relationships))}
        yLabel="Count"
        describe={(index) => layers.map(({ key, name }) => `${name}: ${data[index][key]}`)}
      >
        {({ x, y, band }) =>
          data.map((d, index) => {
            const half = band * 0.4;
            const whole = d.invalid + d.entities + d.relationships;
            let below = 0;
            return layers.map(({ key, name, color }) => {
              const from = below;
              below += d[key];
              if (d[key] === 0) return null;
              return (
                <path
                  key={`${index}-${key}`}
                  data-testid={`bar-${name}`}
                  d={barPath(x(index) - half, x(index) + half, y(below), y(from), below === whole ? CORNER : 0)}
                  fill={color}
                />
              );
            });
          })
        }
      </PlotFrame>
    </Box>
  );
}
