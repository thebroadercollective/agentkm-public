// Session 112 lane L-FE (OI-509): the `final` event's `citations` array for one synthesis
// answer carrying a page, a chunk and a CLAIM-ROW cite — copied key for key from the probe
// eval/reports/session-112/lanes/fe/probes/p01_claim_row_wire.lane.log, which builds the blocks
// through the PRODUCTION km.retrieval.composer.build_blocks_v2 + km.api.ask._cite_payload
// (synthetic values only; no corpus text). Shared by CitationRail.test.tsx and the kitchen
// sink (the Playwright render check), so both render the wire shape, not a hand-invented one.
import type { Citation, CitationClaimRow, CitationSynth } from "../api/types";

export const WIRE_PAGE_CITE: CitationSynth = {
  cite_id: 1,
  kind: "page",
  language: null,
  page: null,
  page_kind: "entity",
  ref_id: "00000000-0000-0000-0000-000000000258",
  source_type: null,
  title: "Pump P-1",
  visual: false,
};

export const WIRE_CHUNK_CITE: CitationSynth = {
  cite_id: 2,
  kind: "chunk",
  language: "en",
  page: null,
  page_kind: null,
  ref_id: "00000000-0000-0000-0000-0000000001f5",
  source_type: "techdoc",
  title: "Pump manual",
  visual: false,
};

export const WIRE_CLAIM_ROW_CITE: CitationClaimRow = {
  advisory: true,
  attribute: "rated pressure",
  char_end: 106,
  char_start: 100,
  cite_id: 3,
  claim_id: "claim0",
  doc_id: "00000000-0000-0000-0000-0000000003b6",
  entity: "Pump P-1",
  kind: "claim_row",
  language: null,
  page: null,
  page_kind: null,
  ref_id: "00000000-0000-0000-0000-000000000384",
  source_type: null,
  supporting_documents: 4,
  title: "Datasheet [7]",
  value: "16 bar",
  visual: false,
};

/** KNOWN-WORSE: a citation kind this client does not know (a future backend tier). It must
 * render a visible "unrenderable citation" marker, never crash the rail or vanish. */
export const UNKNOWN_KIND_CITE = {
  cite_id: 4,
  kind: "hologram",
  ref_id: "00000000-0000-0000-0000-000000000999",
  title: "Some future block",
  page: null,
  visual: false,
} as unknown as Citation;

export const WIRE_CITATIONS: Citation[] = [
  WIRE_PAGE_CITE,
  WIRE_CHUNK_CITE,
  WIRE_CLAIM_ROW_CITE,
  UNKNOWN_KIND_CITE,
];
