// Shared Inspector test fixtures (NOT a test file). Synthetic text only.
import type { TraceAnswer, TraceRow } from "../../api/types";
import { fixtureTrace } from "../TraceTables.fixture";

const pageRows = [
  { kind: "page", page_id: "page-1", title: "Steel" },
  { kind: "page", page_id: "page-2", title: "Melting point" },
];

export const fixtureAnswer: TraceAnswer = {
  answer_id: "22222222-2222-2222-2222-222222222222",
  markdown:
    "Steel melts at about 1,450 °C [1]. The exact value depends on the alloy [3].\n\nCarbon lowers it [4].",
  status: "confirmed",
  answer_language: "en",
  answer_language_requested: "auto",
  created_at: "2026-11-01T21:44:52Z",
  composer_version: "composer-v5-lite",
  coverage: {
    definitions: "cov-v2",
    used: ["d1", "d2"],
    summarised: ["d3"],
    not_read: ["d4"],
    checked_not_kept: ["d5"],
    pool_passages: 4,
    pool_documents: 5,
  },
  citations: [
    {
      cite_id: 1,
      kind: "page",
      ref_id: "page-1",
      title: "Steel",
      page_kind: "entity",
      source_type: null,
      language: null,
      page: null,
      visual: false,
    },
    {
      cite_id: 2,
      kind: "page",
      ref_id: "page-2",
      title: "Melting point",
      page_kind: "topic",
      source_type: null,
      language: null,
      page: null,
      visual: false,
    },
    {
      cite_id: 3,
      kind: "chunk",
      ref_id: "chunk-b",
      title: "Handbook of alloys",
      page_kind: null,
      source_type: "pdf",
      language: "en",
      page: 12,
      visual: false,
    },
    {
      cite_id: 4,
      kind: "chunk",
      ref_id: "chunk-a",
      title: "Metallurgy notes",
      page_kind: null,
      source_type: "pdf",
      language: "en",
      page: 3,
      visual: false,
    },
  ],
  citations_reason: "persisted",
  tensions_rendered: [],
  post_check: {
    synthesis: true,
    citation_ok: true,
    tension_ok: true,
    zero_assertion: false,
    page_only: false,
    attempts: 2,
    context_trim: {
      est_tokens: 4800,
      kept_pages: 2,
      kept_chunks: 2,
      budget_tokens: 48256,
      dropped_pages: 0,
      dropped_chunks: 0,
    },
    tier3: {
      mode: "map_reduce",
      batches: 1,
      triggered: true,
      wall_ms: 1423.6,
      per_batch: [{ digests: 2, passages: 3, notes_kept: 5, notes_dropped: 1 }],
      failed_batches: 0,
      shipped_digests: ["g1", "g2"],
      remainder_passages: 3,
      remainder_documents: 2,
    },
  },
};

/** A synthesis trace: 2 chunk rows (retrieval numbering 1..2) + 2 page rows; delivered numbering
 * puts the pages first, so chunk-b is [3] and chunk-a is [4]. */
export const fixtureSynthTrace: TraceRow = {
  ...fixtureTrace,
  query: "At what temperature does steel melt?",
  router: { ...fixtureTrace.router, path: "point+synthesis" },
  selected: [...fixtureTrace.selected, ...(pageRows as unknown as typeof fixtureTrace.selected)],
  answer: fixtureAnswer,
};

/** OI-791 shape: nothing cleared the floor; the answer rests on pages only. */
export const fixtureFloorMissTrace: TraceRow = {
  ...fixtureTrace,
  query: "Tell me about the history of steel",
  router: { ...fixtureTrace.router, path: "point+synthesis" },
  stages: {
    ...fixtureTrace.stages,
    rerank: [
      { chunk_id: "chunk-b", score: 0.276 },
      { chunk_id: "chunk-a", score: 0.141 },
      { chunk_id: "chunk-c", score: 0.12 },
      { chunk_id: "chunk-v", score: 0.02 },
    ],
    cutoff: { tau: 0.5, keep_top: 38, kept: 0 },
  },
  selected: pageRows as unknown as typeof fixtureTrace.selected,
  answer: {
    ...fixtureAnswer,
    markdown: "Steel has a long history [1].",
    citations: null,
    citations_reason: "not_reconstructible",
    coverage: null,
    post_check: { citation_ok: true, attempts: 1, page_only: true },
  },
};
