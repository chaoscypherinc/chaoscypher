// Copyright (C) 2024-2026 Chaos Cypher, Inc.
// SPDX-License-Identifier: AGPL-3.0-only
import { describe, it, expect } from 'vitest';
import { buildStageStats } from '../stageStats';
import type { Source, ExtractionTaskStats, QualityCounterKey } from '../../../../../types';

const src = (qm: Record<string, unknown>): Source => ({ quality_metrics: qm } as unknown as Source);

/**
 * Every counter the backend has, and where a person sees it. A counter added
 * there does not compile here until it has a place: "counters below" is
 * `ExtractionCounters`, tested in ExtractDetail.test.tsx.
 */
const WHERE_SHOWN: Record<QualityCounterKey, keyof ReturnType<typeof buildStageStats> | 'counters below'> = {
  loader_warnings_count: 'load',
  loader_files_skipped: 'load',
  loader_replacement_chars_count: 'load',
  loader_pdf_pages_failed: 'load',
  loader_docx_paragraphs_skipped: 'load',
  loader_xlsx_rows_skipped: 'load',
  loader_csv_rows_truncated: 'load',
  loader_epub_chapters_skipped: 'load',
  vision_pages_truncated: 'load',
  vision_pages_sampled_quick_mode: 'load',
  cleaner_lines_removed: 'clean',
  cleaner_paragraphs_deduplicated: 'clean',
  cleaner_chars_removed: 'clean',
  cleaner_plugin_load_failures: 'clean',
  ocr_cleaner_skipped_by_predicate: 'clean',
  chunks_coalesced_count: 'chunk',
  chunker_normalize_drops: 'chunk',
  chunker_prestrip_lines_removed: 'chunk',
  chunks_skipped_by_depth: 'chunk',
  standalone_chunk_failures: 'chunk',
  user_regex_timeout_hits: 'chunk',
  llm_chunks_truncated: 'counters below',
  llm_chunks_aborted_by_loop: 'counters below',
  llm_chunks_zero_yield: 'counters below',
  llm_chunks_rescued_by_fallback: 'counters below',
  llm_chunks_timed_out: 'counters below',
  llm_chunks_failed_permanent: 'counters below',
  parser_lines_dropped: 'counters below',
  chunks_rerun_total: 'counters below',
  relationships_dropped_type_unmatched: 'counters below',
  relationships_type_fuzzy_matched: 'counters below',
  relationships_type_fell_through: 'counters below',
  semantic_dedup_fallbacks: 'filter',
  dedup_entities_merged: 'filter',
  structural_entities_filtered: 'filter',
  orphan_entities_filtered: 'filter',
  evidence_less_entities_dropped: 'filter',
  plausibility_entities_flagged: 'filter',
  unplaced_type_entities_flagged: 'filter',
  relationships_dropped_invalid: 'filter',
  relationships_dropped_capped: 'filter',
  relationships_unmatched_label_kept: 'filter',
  relationships_type_mismatch_kept: 'filter',
  relationships_direction_corrected: 'filter',
  evidence_entities_dropped: 'filter',
  entities_unevidenced_kept: 'filter',
  excluded_entities_kept: 'filter',
  aliases_crossed_known_dropped: 'filter',
  referents_unevidenced_demoted: 'filter',
  evidence_relationships_dropped: 'filter',
  relationships_unevidenced_kept: 'filter',
  aggregator_relationships_dropped: 'filter',
  citations_skipped_no_chunk_index: 'commit',
  citations_skipped_index_not_mapped: 'commit',
  embedding_chunk_failures: 'commit',
  embedding_dimension_mismatches: 'commit',
};

describe('buildStageStats', () => {
  it('emits non-zero clean + filter counters and drops zeros', () => {
    const res = buildStageStats(
      src({ cleaner_chars_removed: 5000, cleaner_lines_removed: 18, structural_entities_filtered: 0, orphan_entities_filtered: 15, evidence_less_entities_dropped: 2 }),
      null,
    );
    expect(res.clean.map((i) => i.label)).toContain('Removed');
    expect(res.clean.map((i) => i.label)).toContain('Lines');
    // structural=0 dropped; orphans kept flagged, then the evidence-less ones dropped
    expect(res.filter.map((i) => i.label)).toEqual(['Unconnected', 'No evidence']);
  });

  it('shows the per-chunk entities and the edges kept flagged instead of dropped', () => {
    const res = buildStageStats(
      src({ plausibility_entities_flagged: 4, unplaced_type_entities_flagged: 2, relationships_dropped_capped: 3 }),
      null,
    );
    expect(res.filter.map((i) => i.label)).toEqual(['Low plausibility', 'Unplaced type', 'Capped rels']);
    expect(res.filter.find((i) => i.label === 'Capped rels')?.description).toContain('kept');
  });

  it('shows the unevidenced relationships kept before the ones still dropped', () => {
    const res = buildStageStats(
      src({ relationships_unevidenced_kept: 157, evidence_relationships_dropped: 1 }),
      null,
    );
    expect(res.filter.map((i) => [i.label, i.value])).toEqual([
      ['Unevidenced', 157],
      ['No-entity rels', 1],
    ]);
  });

  it('shows the entities and relationships the last three filters keep flagged', () => {
    const res = buildStageStats(
      src({
        entities_unevidenced_kept: 1,
        evidence_entities_dropped: 2,
        excluded_entities_kept: 3,
        relationships_unmatched_label_kept: 4,
        relationships_type_mismatch_kept: 5,
      }),
      null,
    );
    expect(res.filter.map((i) => [i.label, i.value])).toEqual([
      ['Unevidenced ents', 1],
      ['No-evidence ents', 2],
      ['Excluded names', 3],
      ['Unmatched labels', 4],
      ['Type mismatches', 5],
    ]);
    expect(res.filter.find((i) => i.label === 'Unmatched labels')?.description).toContain('kept');
  });

  it('shows what the known-entities guards took off pass 1', () => {
    const res = buildStageStats(
      src({ excluded_entities_kept: 1, aliases_crossed_known_dropped: 2, referents_unevidenced_demoted: 3 }),
      null,
    );
    expect(res.filter.map((i) => [i.label, i.value])).toEqual([
      ['Excluded names', 1],
      ['Crossed aliases', 2],
      ['Demoted or flagged names', 3],
    ]);
  });

  it.each(Object.entries(WHERE_SHOWN))('shows the counter %s in the %s column', (counter, where) => {
    const stats = buildStageStats(src({ [counter]: 7, vector_indexing_status: 'indexed' }), null);
    const shown = Object.entries(stats).filter(([, items]) => items.length > 0).map(([stage]) => stage);
    expect(shown).toEqual(where === 'counters below' ? [] : [where]);
  });

  it('says which kinds of HTML elements and slide shapes were left out', () => {
    const { load } = buildStageStats(
      src({
        loader_html_dropped_tags: { aside: 1, nav: 12, script: 4 },
        loader_pptx_shapes_skipped: { picture: 2 },
      }),
      null,
    );
    expect(load.map((i) => [i.label, i.value])).toEqual([
      ['Tags dropped', 17],
      ['Shapes skipped', 2],
    ]);
    expect(load[0].description).toContain('nav 12, script 4, aside 1');
  });

  it('drops vector_indexing_status when indexed, keeps it when degraded', () => {
    expect(buildStageStats(src({ vector_indexing_status: 'indexed' }), null).commit).toEqual([]);
    const degraded = buildStageStats(src({ vector_indexing_status: 'degraded' }), null).commit;
    expect(degraded.map((i) => i.label)).toContain('Search index');
  });

  it('summarizes extract from llmStats (chunks + retried)', () => {
    const stats = { total_tasks: 31, total_retries: 2 } as unknown as ExtractionTaskStats;
    const ex = buildStageStats(src({}), stats);
    expect(ex.extract.map((i) => i.label)).toEqual(['Chunks', 'Retried']);
  });
});
