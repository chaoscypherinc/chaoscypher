// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { createElement, useState } from 'react';
import { Box, IconButton, Typography } from '@mui/material';
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import { CategoricalPalette } from '../../../../../theme/charts';
import { surfaceSx } from '../../../../../theme/cardStyles';
import { getColorForTemplate } from '../../../../../utils/colorUtils';
import { getMuiIcon } from '../../../../../utils/icons';
import { cleanTypeName } from '../formatters';
import { deduplicateColors } from '../chartColors';
import type { TemplateInfo } from '../hooks/useOverviewData';

interface DistributionChartProps {
  title: string;
  distribution: Record<string, number>;
  typeToTemplate: Map<string, TemplateInfo>;
  defaultIcon: string;
}

/** Rows shown per page. Fixed so both distribution charts are the same height. */
const PAGE_SIZE = 7;
const ROW_HEIGHT = 36;

/**
 * Generic horizontal bar chart for entity-type or relationship-type
 * distributions. Pulls icon + color from `typeToTemplate` when the
 * type maps to a known template, falling back to the categorical
 * palette and `defaultIcon` otherwise.
 *
 * Items beyond one page are reached via the prev/next pager at the bottom; the
 * chart body is a fixed height (``PAGE_SIZE`` rows) so two charts stacked
 * beside the Knowledge map line up at equal sizes.
 */
export function DistributionChart({
  title,
  distribution,
  typeToTemplate,
  defaultIcon,
}: DistributionChartProps) {
  const [page, setPage] = useState(0);

  const allChartData = Object.entries(distribution)
    .map(([type, count]) => {
      const cleaned = cleanTypeName(type);
      const tpl = typeToTemplate.get(cleaned.toLowerCase());
      const tplColor = tpl?.color || (tpl ? getColorForTemplate(tpl.id) : null);
      return {
        name: cleaned,
        count: count as number,
        templateColor: tplColor,
        templateIcon: tpl?.icon || defaultIcon,
      };
    })
    .sort((a, b) => b.count - a.count);

  const pageCount = Math.max(1, Math.ceil(allChartData.length / PAGE_SIZE));
  // Clamp during render so a shrinking dataset can't strand us past the end.
  const currentPage = Math.min(page, pageCount - 1);
  const start = currentPage * PAGE_SIZE;
  const chartData = allChartData.slice(start, start + PAGE_SIZE);
  const dedupedColors = deduplicateColors(chartData, CategoricalPalette);

  const largest = Math.max(1, ...chartData.map((d) => d.count));

  return (
    <Box sx={{ flex: 1, p: 2, ...surfaceSx }}>
      <Typography variant="subtitle2" sx={{ color: 'text.secondary', mb: 1 }}>
        {title}
      </Typography>
      <Box
        sx={{ height: PAGE_SIZE * ROW_HEIGHT + 20, display: 'flex', flexDirection: 'column', justifyContent: 'space-around' }}
      >
        {chartData.map((d, index) => (
          <Box
            key={`${d.name}-${index}`}
            sx={{ display: 'grid', gridTemplateColumns: '132px 16px 1fr', alignItems: 'center', gap: 1, pr: 6 }}
          >
            <Typography noWrap title={d.name} sx={{ fontSize: 12, textAlign: 'right', color: 'text.secondary' }}>
              {d.name}
            </Typography>
            {createElement(getMuiIcon(d.templateIcon), {
              style: { fontSize: 16, color: dedupedColors[index] },
            })}
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
              <Box
                data-testid="distribution-bar"
                sx={{
                  flexShrink: 0,
                  width: `${(d.count / largest) * 100}%`,
                  // Next to a very large count, a small one is still there.
                  minWidth: d.count > 0 ? 2 : 0,
                  height: 24,
                  bgcolor: dedupedColors[index],
                  borderRadius: '0 4px 4px 0',
                }}
              />
              <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>{d.count.toLocaleString()}</Typography>
            </Box>
          </Box>
        ))}
      </Box>
      {/* Fixed-height footer (pager when multi-page, count otherwise) so both
          charts stay the same overall size. */}
      <Box
        sx={{ display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 1, mt: 1, minHeight: 32 }}
      >
        {pageCount > 1 ? (
          <>
            <IconButton
              size="small"
              aria-label="Previous page"
              disabled={currentPage === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
            >
              <ChevronLeftIcon fontSize="small" />
            </IconButton>
            <Typography variant="caption" sx={{ color: 'text.secondary', minWidth: 92, textAlign: 'center' }}>
              {`Page ${currentPage + 1} of ${pageCount}`}
            </Typography>
            <IconButton
              size="small"
              aria-label="Next page"
              disabled={currentPage >= pageCount - 1}
              onClick={() => setPage((p) => Math.min(pageCount - 1, p + 1))}
            >
              <ChevronRightIcon fontSize="small" />
            </IconButton>
          </>
        ) : (
          <Typography variant="caption" sx={{ color: 'text.secondary' }}>
            {`${allChartData.length} ${allChartData.length === 1 ? 'type' : 'types'}`}
          </Typography>
        )}
      </Box>
    </Box>
  );
}
