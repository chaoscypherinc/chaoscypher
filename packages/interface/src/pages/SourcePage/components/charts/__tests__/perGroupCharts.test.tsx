// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only

import { describe, expect, it } from 'vitest';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { EntityDensityChart } from '../EntityDensityChart';
import { ProcessingTimeChart } from '../ProcessingTimeChart';
import { niceTicks, tickLabels } from '../niceTicks';
import type { ExtractionChartTask } from '../../../../../types';

const task = (index: number, more: Partial<ExtractionChartTask> = {}): ExtractionChartTask => ({
  id: `t${index}`, chunk_index: index, status: 'completed', retry_count: 0,
  entity_count: 0, relationship_count: 0, invalid_relationship_count: 0, ...more,
});
const number = (element: Element, name: string) => Number(element.getAttribute(name));

describe('niceTicks', () => {
  it.each([
    [0, [0, 0.5, 1]],
    [3, [0, 1, 2, 3]],
    [37, [0, 10, 20, 30, 40]],
    [0.35, [0, 0.1, 0.2, 0.3, 0.4]],
    [1000, [0, 500, 1000]],
  ])('covers %d with round steps', (max, ticks) => {
    expect(niceTicks(max)).toEqual(ticks);
  });
});

describe('tickLabels', () => {
  it.each([
    [[0, 20, 40], 's', ['0s', '20s', '40s']],
    [[0, 5000, 10000], '', ['0', '5000', '10000']],
    [[0, 50000, 100000, 150000], '', ['0', '50k', '100k', '150k']],
    [[0, 500000, 1000000, 1500000], '', ['0', '500k', '1M', '1.5M']],
    [[0, 4000000, 12000000], '', ['0', '4M', '12M']],
    [[0, 5000, 10000], 's', ['0', '5k', '10k']],
  ])('%j%s reads %j', (ticks, unit, labels) => {
    expect(tickLabels(ticks, unit)).toEqual(labels);
  });
});

/** The edges of a bar, and whether its top is rounded, from its path. */
function bar(element: Element) {
  const d = element.getAttribute('d')!;
  const [, bottom, shoulder, top] = d.match(/^M\S+ (\S+?)V(\S+?)Q\S+ (\S+)/)!.map(Number);
  return { top, bottom, height: bottom - top, rounded: shoulder > top };
}

describe('<EntityDensityChart />', () => {
  const tasks = [
    task(0, { entity_count: 6, relationship_count: 3, invalid_relationship_count: 1 }),
    task(1, { entity_count: 3 }),
  ];

  it('stacks invalid, entities and relationships without gaps or overlap', () => {
    render(<EntityDensityChart chartTasks={tasks} />);
    const invalid = bar(screen.getByTestId('bar-Invalid'));
    const [entities, second] = screen.getAllByTestId('bar-Entities').map(bar);
    const relationships = bar(screen.getByTestId('bar-Relationships'));
    expect(entities.height).toBeCloseTo(invalid.height * 6);
    expect(second.height).toBeCloseTo(relationships.height);
    expect(entities.bottom).toBeCloseTo(invalid.top);
    expect(relationships.bottom).toBeCloseTo(entities.top);
    // Only what is on top of its stack is rounded.
    expect([invalid, entities, relationships, second].map((b) => b.rounded)).toEqual([false, false, true, true]);
  });

  const show = () => {
    render(<EntityDensityChart chartTasks={[...tasks, task(2, { entity_count: 1 })]} />);
    return screen.getByRole('group', { name: /per chunk group/i });
  };

  it('names the numbers of the group under the pointer', () => {
    const chart = show();
    fireEvent.pointerMove(chart, { clientX: 60 });
    expect(screen.getByRole('status')).toHaveTextContent('Group 1Invalid: 1Entities: 6Relationships: 3');
    fireEvent.pointerLeave(chart, { pointerType: 'mouse' });
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('shows the first group on focus, and moves by arrows, Home and End', () => {
    const chart = show();
    act(() => chart.focus());
    expect(screen.getByRole('status')).toHaveTextContent('Group 1');
    for (const [key, group] of [['ArrowRight', 2], ['End', 3], ['ArrowRight', 3], ['ArrowLeft', 2], ['Home', 1], ['ArrowLeft', 1]]) {
      fireEvent.keyDown(chart, { key });
      expect(screen.getByRole('status')).toHaveTextContent(`Group ${group}`);
    }
    act(() => chart.blur());
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('keeps what a finger tapped after it is lifted', () => {
    const chart = show();
    fireEvent.pointerDown(chart, { clientX: 380, pointerType: 'touch' });
    act(() => chart.focus());
    fireEvent.pointerLeave(chart, { pointerType: 'touch' });
    expect(screen.getByRole('status')).toHaveTextContent('Group 3');
  });

  it('says there is nothing yet', () => {
    render(<EntityDensityChart chartTasks={[]} />);
    expect(screen.getByText('No extraction data available yet')).toBeInTheDocument();
  });
});

describe('<ProcessingTimeChart />', () => {
  it('places each group by its number and marks the retried ones', () => {
    const { container } = render(
      <ProcessingTimeChart
        chartTasks={[
          task(0, { llm_duration_ms: 1000 }),
          task(1, { llm_duration_ms: 2000, retry_count: 1 }),
          task(4, { llm_duration_ms: 4000 }),
          task(5),
        ]}
      />,
    );
    const [a, b, c, ...rest] = [...container.querySelectorAll('circle')];
    expect(rest).toEqual([]);
    expect((number(c, 'cx') - number(a, 'cx')) / (number(b, 'cx') - number(a, 'cx'))).toBeCloseTo(4);
    expect(number(a, 'cy')).toBeGreaterThan(number(b, 'cy'));
    expect(b.getAttribute('fill')).not.toBe(a.getAttribute('fill'));
    expect(c.getAttribute('fill')).toBe(a.getAttribute('fill'));
  });

  it('draws a single group', () => {
    const { container } = render(<ProcessingTimeChart chartTasks={[task(0, { llm_duration_ms: 1500 })]} />);
    expect(number(container.querySelector('circle')!, 'cx')).toBeGreaterThan(0);
  });
});
