// Shared test fixture (NOT a test file — importing a *.test.tsx module would
// re-register its suite in the importer, see T9-DA-2).
import type { TraceRow } from "../api/types";

/** Fixture matching the pinned trace jsonb shapes (wave-3b plan). */
export const fixtureTrace: TraceRow = {
  trace_id: "11111111-1111-1111-1111-111111111111",
  user_id: "alice",
  query: "температура плавления стали",
  query_language: "ru",
  router: {
    normalized_query: "температура плавления стали",
    query_language: "ru",
    path: "point",
  },
  stages: {
    arms: {
      dense_text: [
        { chunk_id: "chunk-a", score: 0.71, rank: 1 },
        { chunk_id: "chunk-b", score: 0.65, rank: 2 },
      ],
      dense_visual: [{ chunk_id: "chunk-v", score: 0.4, rank: 1 }],
      fts: [
        { chunk_id: "chunk-b", score: 0.09, rank: 1 },
        { chunk_id: "chunk-c", score: 0.05, rank: 2 },
      ],
    },
    fusion: [
      { chunk_id: "chunk-b", rrf_score: 0.032, arm_ranks: { dense_text: 2, fts: 1 } },
      { chunk_id: "chunk-a", rrf_score: 0.016, arm_ranks: { dense_text: 1 } },
      { chunk_id: "chunk-c", rrf_score: 0.015, arm_ranks: { fts: 2 } },
      { chunk_id: "chunk-v", rrf_score: 0.016, arm_ranks: { dense_visual: 1 } },
    ],
    rerank: [
      { chunk_id: "chunk-b", score: 0.93 },
      { chunk_id: "chunk-a", score: 0.51 },
      { chunk_id: "chunk-c", score: 0.11 },
      { chunk_id: "chunk-v", score: 0.02 },
    ],
    cutoff: { tau: 0.3, keep_top: 12, kept: 2 },
    ef_search: 120,
    iterative_scan: "strict_order",
    timings_ms: { embed: 41.5, dense_text: 3.2, fts: 1.9, fuse: 0.2, rerank: 220.1 },
  },
  selected: [
    { chunk_id: "chunk-b", cite_id: 1, rerank_score: 0.93 },
    { chunk_id: "chunk-a", cite_id: 2, rerank_score: 0.51 },
  ],
  answer_id: "22222222-2222-2222-2222-222222222222",
};
