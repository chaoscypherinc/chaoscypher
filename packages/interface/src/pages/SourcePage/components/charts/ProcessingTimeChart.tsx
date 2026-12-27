// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

/**
 * Processing Time Distribution Chart.
 *
 * Scatter chart showing LLM processing duration per chunk group.
 * Orange dots indicate groups that required retries.
 */

import { Typography, Box, useTheme } from '@mui/material';
import type { ExtractionChartTask, ExtractionTaskStats } from '../../../../types';
import { PlotFrame } from './PlotFrame';

interface ProcessingTimeChartProps {
  chartTasks: ExtractionChartTask[];
  stats?: ExtractionTaskStats | null;
  height?: number;
}

export function ProcessingTimeChart({ chartTasks, stats: _stats, height = 250 }: ProcessingTimeChartProps) {
  const theme = useTheme();

  // Filter tasks with timing data (uses ALL tasks from chartTasks)
  const data = chartTasks
    .filter((t) => t.llm_duration_ms != null && t.llm_duration_ms > 0)
    .map((t) => ({
      group: t.chunk_index + 1,
      duration: (t.llm_duration_ms ?? 0) / 1000,
      retries: t.retry_count,
    }));

  if (data.length === 0) {
    return (
      <Box sx={{ height: 140, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography sx={{ color: 'text.secondary', fontSize: '0.75rem' }}>
          No timing data available yet
        </Typography>
      </Box>
    );
  }

  // Calculate statistics for reference lines
  const durations = data.map((d) => d.duration);
  const avg = durations.reduce((a, b) => a + b, 0) / durations.length;
  const sorted = [...durations].sort((a, b) => a - b);
  const p95 = sorted[Math.floor(sorted.length * 0.95)] || avg;

  return (
    <PlotFrame
      label="Processing time per chunk group, in seconds"
      height={height}
      groups={data.map((d) => d.group)}
      spread="number"
      yMax={Math.max(...durations)}
      yLabel="Duration (s)"
      yUnit="s"
      describe={(index) => [`Duration: ${data[index].duration.toFixed(2)}s`]}
    >
      {({ x, y, left, right }) => (
        <>
          <line x1={left} x2={right} y1={y(avg)} y2={y(avg)} stroke={theme.palette.success.main} strokeDasharray="3 3" />
          <line x1={left} x2={right} y1={y(p95)} y2={y(p95)} stroke={theme.palette.warning.main} strokeDasharray="3 3" />
          {data.map((d, index) => (
            <circle
              key={index}
              cx={x(index)}
              cy={y(d.duration)}
              r={4}
              fill={d.retries > 0 ? theme.palette.warning.main : theme.palette.primary.main}
            />
          ))}
        </>
      )}
    </PlotFrame>
  );
}
