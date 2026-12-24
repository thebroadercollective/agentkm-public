// TypeScript mirrors of the pinned Wave 3b API contract
// (docs/plans/wave-3b-retrieval-answers.md, "API contract (pinned)").
// Task 9 extends this file with trace/probe/admin payload types.

import type { UserStoreSummary } from "./store";

export interface UserCtx {
  user_id: string;
  display: string;
  role: "user" | "admin";
  can_adjudicate: boolean;
}

/**
 * Citations array carried by the `final` SSE event.
 *
 * The backend (`km.api.ask._cite_payload`) ships TWO shapes on the same wire:
 *
 *  - v1 (`CitationPoint`) — the point-retrieval path (`CiteBlock`): a raw chunk
 *    with full provenance offsets (`chunk_id`/`doc_title`/`char_start`/`char_end`).
 *  - v2 (`CitationSynth`) — the synthesis path (`CiteBlockV2`, the live default
 *    since Wave 5): a fused `page` OR `chunk` block carrying `kind`/`ref_id`/`title`,
 *    with NO `chunk_id`/`doc_title`. `ref_id` is a `page_id` (kind='page') or a
 *    `chunk_id` (kind='chunk').
 *
 *  - claim row (`CitationClaimRow`, session 112 lane L-FE, OI-509) — redesign row 4's
 *    claim-table tier (DARK behind `[retrieval.redesign].claim_table_mode`): a fact-table
 *    row cited through its cluster's PRIMARY claim. `ref_id` is the chunk HOLDING the
 *    claim, `char_start`/`char_end` the claim's CANONICAL span inside that chunk; the rail
 *    resolves it through the chunk citation's own route,
 *    `/chunks/{ref_id}/view?span_start=&span_end=`, which highlights the claim's span.
 *
 * `Citation` is a discriminated union on the PRESENCE of `kind` — narrow with
 * `"kind" in c` (true → `CitationSynth | CitationClaimRow`, false → `CitationPoint`),
 * then on `kind`. The wire may carry a kind this client does not know; the rail treats
 * any other `kind` as UNRENDERABLE and says so visibly (never crashes, never hides it).
 */
export interface CitationPoint {
  cite_id: number;
  /** R-147-197: the document's title, put here by the client from the response's `display_titles`
   * (api/displayTitles.ts); never on the wire's citation. */
  display_title?: string;
  chunk_id: string;
  doc_id: string;
  doc_title: string;
  page: number | null;
  char_start: number;
  char_end: number;
  visual: boolean;
}

export interface CitationSynth {
  cite_id: number;
  /** R-147-197: the document's title, put here by the client from the response's `display_titles`
   * (api/displayTitles.ts); never on the wire's citation. */
  display_title?: string;
  kind: "page" | "chunk";
  /** page_id (kind='page') | chunk_id (kind='chunk'). */
  ref_id: string;
  title: string;
  /** 'entity'|'topic' on page blocks; null on chunk blocks. */
  page_kind: string | null;
  source_type: string | null;
  language: string | null;
  page: number | null;
  visual: boolean;
  /** Page blocks only (session 138 L-FIX, backend MINOR-4): the page revision the composer saw; null/absent on
   * an older or reconstructed answer (its page text is then the CURRENT revision). */
  rev?: number | null;
}

export interface CitationClaimRow {
  cite_id: number;
  /** R-147-197: the document's title, put here by the client from the response's `display_titles`
   * (api/displayTitles.ts); never on the wire's citation. */
  display_title?: string;
  kind: "claim_row";
  /** The chunk_id HOLDING the claim — resolved via `/chunks/{ref_id}/view`. */
  ref_id: string;
  /** The primary claim's document title. */
  title: string;
  page_kind: null;
  source_type: null;
  language: null;
  page: null;
  visual: boolean;
  claim_id: string;
  doc_id: string | null;
  /** CANONICAL-frame span of the primary claim (inside the holding chunk). */
  char_start: number | null;
  char_end: number | null;
  advisory: boolean | null;
  /** Distinct documents among the cluster's retrievable members. */
  supporting_documents: number | null;
  /** The row's fact (`entity · attribute = value`); absent on a pre-OI-509 server. */
  entity?: string | null;
  attribute?: string | null;
  value?: string | null;
}

export type Citation = CitationPoint | CitationSynth | CitationClaimRow;

/** R-147-197: chunk id (a point cite's `chunk_id`, a chunk / claim-row cite's `ref_id`) -> its document's stored title.
 * Beside the citations, never in them; absent when no source has a title to show. */
export type DisplayTitles = Record<string, string>;

/**
 * One cited picture of a served answer (lane s147-inlinepics, owner R-147-23: a cited picture is shown inline, under
 * the sentence that cites it). The server names one per CITED citation (its [n] is in the text) whose chunk points at
 * a picture: a visual chunk's own figure crop, or a picture-description chunk resolved to its figure's crop
 * (src/km/api/cited_pictures.py). `url` / `page_url` are served by the scope's own image route (`/derived/pages/…`,
 * or the always-personal `/me/store/pages/…` in scope `mine`, CONTRACTS C-C 3.1 / 3.3) and still pass
 * `personalSafeImageUrl` at render time. Absent on an older server.
 */
export interface AnswerPicture {
  /** The citation (its `cite_id`, the same numbering as the text's [n]) this picture belongs to. */
  cite_id: number;
  /** The cited chunk the picture was resolved from (provenance). */
  chunk_id: string;
  /** The figure crop. */
  url: string;
  /** The page the figure is on. */
  page: number;
  /** The full-page render of that page when one exists (an OCR'd page), else null. */
  page_url: string | null;
  /** The figure's own caption label when the document links one, else null (never a model description). */
  label: string | null;
}

/** Terminal answer status (src/km/retrieval/ask.py STATUS_*). `appended` = a missing tension
 * callout was mechanically appended (synthesis + point paths); session 138 L-B adds it here
 * (it was always on the wire, review M-1). */
export type AnswerStatus = "confirmed" | "replaced" | "flagged" | "appended";

/** `meta` SSE event payload. The conversation keys (session 141, API-CONTRACT §2) are ABSENT on a single-shot ask
 * and whenever `[conversation].enabled` is false. */
export interface AskMeta {
  trace_id: string;
  conversation_id?: string;
  turn_index?: number;
  attempt?: number;
}

/** `token` SSE event payload. */
export interface AskToken {
  delta: string;
}

/**
 * `progress` SSE event payload (`km.api.ask` emits it from `run_ask`'s callbacks).
 * `stage` is a short lower-case label — `"composing"` (synthesis path), `"reasoning"`
 * (OI-404: the model is thinking and nothing streams yet; any path, reasoning serve
 * only) and `"revising"` (OI-404: the non-streamed regeneration after a draft failed
 * its checks; any path). Treat it as an open vocabulary and render it as-is rather
 * than switching on known values, so a new backend stage shows up without a UI change.
 * `reasoning_chars` rides only on `"reasoning"` frames: a running COUNT of the model's
 * reasoning-trace characters (the trace itself never reaches the client).
 */
export interface AskProgress {
  stage: string;
  reasoning_chars?: number;
}

/**
 * The progress stages the backend emits (session 138 L-B, B9 / review M-1), in stream order:
 * `retrieving` (first frame of every ask, BEFORE `meta` — retrieval starts before the trace exists)
 * -> `composing` (synthesis path only) -> `reasoning`* (reasoning serve only) -> draft `token`s
 * -> `checking` (once, right after the draft: the post-checks start; every path that composed —
 * the empty-selection template skips it) -> `revising`? (the non-streamed regeneration after a
 * failed check) -> `final`. "Writing" is derived client-side from the first `token` frame. The
 * vocabulary stays OPEN: render unknown stages as-is.
 */
export type KnownProgressStage = "retrieving" | "composing" | "reasoning" | "revising" | "checking";

/** `final` SSE event payload. The conversation keys (session 141, API-CONTRACT §2) are additive and absent on a
 * single-shot ask; on a conversation turn `citations[].cite_id` carries the conversation-GLOBAL number. */
export interface AskFinal {
  answer_id: string;
  status: AnswerStatus;
  markdown: string;
  citations: Citation[];
  query_language: string;
  conversation_id?: string;
  turn_index?: number;
  attempt?: number;
  turn_kind?: TurnKind;
  /** Sources this turn delivered for the first time: `{cite_n, ...cite_payload}`. */
  sources_added?: ConversationSourceAdded[];
  /** R-141-21 (API-CONTRACT v1.4 §8): present only when the interpreter read a topic switch. */
  notice?: TurnNotice;
  /** R-147-23: the cited pictures (same numbering as `citations`); absent on an older server. */
  pictures?: AnswerPicture[];
  display_titles?: DisplayTitles;
}

/** `error` SSE event payload. */
export interface AskError {
  detail: string;
  /** km.api.ask's wire discriminator, derived from the exception TYPE only (never its text): a model-plane failure
   * ("model_unavailable") vs an internal bug ("internal"). Session 141 integration I7 (UIWIRE C4 / UISHELL C3). */
  error_class?: "model_unavailable" | "internal";
}

/** GET /documents?q= item. */
export interface DocumentHit {
  doc_id: string;
  filename: string;
  title: string | null;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  status: string;
}

/**
 * GET /chunks/{chunk_id}/view payload (citation viewer).
 *
 * OFFSET FRAME PINNED (Task 5 reconcile, T5-F2): `char_start`/`char_end` are
 * offsets INTO `text` (the returned excerpt), NOT canonical-text offsets.
 * The backend (Task 10) returns the excerpt as a canonical-text slice with
 * ±400 chars of context and must translate the chunk's canonical span into
 * this excerpt-relative frame (`chunk.char_start - excerpt_canonical_start`,
 * clamped to [0, text.length]). Task 10 must integration-test that
 * `text.slice(char_start, char_end)` equals the chunk's span text.
 * The offsets are Python str indices, i.e. CODE POINTS — not JS UTF-16 units:
 * slice `Array.from(text)`, never `text` itself, or an astral character before
 * the span shifts the highlight (session 112 L-FE, Fable r1 MAJOR 1).
 *
 * NOTE: `Citation.char_start/char_end` (the `final` SSE payload) remain
 * CANONICAL-frame — the two frames deliberately differ.
 */
export interface ChunkView {
  text: string;
  char_start: number;
  char_end: number;
  doc_id: string;
  doc_title: string;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  page: number | null;
  language: string;
  visual: boolean;
  page_image_url: string | null;
  /** What `page_image_url` shows: "figure" = the cited figure's own crop, "page" = the full-page render, null = no
   * image (lane s147-inlinepics, review L-2: the wording follows it). Absent on an older server. */
  page_image_kind?: "figure" | "page" | null;
  /** The cited picture's crop: a visual chunk's own, or a picture-DESCRIPTION chunk's figure (review L-1); null
   * when the passage is no picture or its crop is not on disk. Absent on an older server. */
  picture_url?: string | null;
  /** The full-page render of the picture's page when one exists (review L-3: offered beside a crop). */
  page_render_url?: string | null;
  /** The figure's own caption label, else null. */
  picture_label?: string | null;
}

// ---------------------------------------------------------------------------
// Trace payloads (GET /traces/{trace_id}) — mirrors the pinned jsonb shapes in
// docs/plans/wave-3b-retrieval-answers.md ("Trace jsonb shapes"). Task 7
// writes these; the Inspector reads them.
// ---------------------------------------------------------------------------

/** One per-arm candidate inside `stages.arms.<arm>`. */
export interface TraceArmEntry {
  chunk_id: string;
  score: number;
  rank: number;
}

/** One entry of `stages.fusion` (top selected + below_cutoff_top, FR-R7). */
export interface TraceFusionEntry {
  chunk_id: string;
  rrf_score: number;
  /** arm name -> rank; absent key = not in that arm's list. */
  arm_ranks: Record<string, number>;
}

/** One entry of `stages.rerank`. */
export interface TraceRerankEntry {
  chunk_id: string;
  score: number;
}

export interface TraceCutoff {
  tau: number;
  keep_top: number;
  kept: number;
}

export interface TraceStages {
  arms: Record<string, TraceArmEntry[]>;
  fusion: TraceFusionEntry[];
  rerank: TraceRerankEntry[];
  cutoff: TraceCutoff;
  ef_search: number;
  /** hnsw.iterative_scan the session used (session-32 OI-16 fix); null pre-fix. */
  iterative_scan: string | null;
  timings_ms: Record<string, number>;
  /** OI-217 lever B (session 35): the query the rerank ACTUALLY ran with. Always present
   * on new traces (== normalized_query when the lever is off / no-op / failed); absent on
   * pre-lever traces, hence optional. */
  rerank_query?: string;
  rerank_query_language?: string | null;
  /** Session 111: which reranker scored the trace. Only the per-passage coordinates are read
   * here — under query_mode "per_passage_language" (lane ppl) `rerank_query` scored ONLY the
   * `n_translated` passages in `translated_language`; every other passage used the normalized
   * query. */
  rerank_model?: {
    query_mode?: string;
    passage_query?: TracePassageQuery;
  } | null;
}

/** `stages.rerank_model.passage_query` (query_mode "per_passage_language", session 111 lane ppl). */
export interface TracePassageQuery {
  translated_language: string | null;
  n_original: number;
  n_translated: number;
  calls: number;
}

/** `retrieval_traces.router` jsonb (addendum M1 — normalized query, no rewrite). */
export interface TraceRouter {
  normalized_query: string;
  query_language: string;
  path: string;
}

/** One entry of the trace's `selected` jsonb. */
export interface TraceSelectedEntry {
  chunk_id: string;
  cite_id: number;
  rerank_score: number;
}

/** Full trace row returned by GET /traces/{trace_id}. */
export interface TraceRow {
  trace_id: string;
  user_id: string;
  ts?: string;
  query?: string;
  query_language?: string;
  router: TraceRouter;
  stages: TraceStages;
  selected: TraceSelectedEntry[];
  answer_id: string | null;
  /** Session 138 L-B (B1): the delivered answer, or null when the trace has no answer row
   * (a crash between trace and answer persistence). Absent on a pre-B1 server. */
  answer?: TraceAnswer | null;
  /** Session 141 (API-CONTRACT §3): null for a single-shot trace; absent on a pre-141 server. The SPA redirects
   * `/ask/<trace_id>` to `/ask/c/<conversation_id>#t<turn_index>`. */
  conversation_id?: string | null;
  turn_index?: number | null;
  /** API-CONTRACT v1.2 (session 141 integration I6): present ONLY on a conversation turn's trace (lever on) —
   * the turn's kind, the text the user typed, its attempt and the stored turn_context (DESIGN §6.7). */
  turn_kind?: TurnKind;
  user_text?: string;
  attempt?: number | null;
  turn_context?: Record<string, unknown> | null;
}

// ---------------------------------------------------------------------------
// Probe (POST /probe {trace_id, doc_id}) — pinned ProbeResult dataclass.
// ---------------------------------------------------------------------------

export interface ProbeResult {
  doc_id: string;
  trace_id: string;
  best_chunk_id: string | null;
  arm_scores: Record<string, number | null>;
  rerank_score: number | null;
  /** Honest insertion rank into the trace's stored fused list; null = n/a. */
  would_be_rank: number | null;
  doc_status: string;
  retrievable_chunks: number;
  explanation: string;
}

// ---------------------------------------------------------------------------
// Admin payloads (Task 8 backend; field names from the plan's Task 8 section).
// ---------------------------------------------------------------------------

export interface QuarantineRegion {
  page_start: number | null;
  page_end: number | null;
  reason: string;
  /**
   * `doc_regions.status` (OI-143): `'quarantined'` = pages LOST, `'degraded'` =
   * kept but force-accepted (OCR_NO_TEXT / OCR_RUNAWAY / EXTRACT_TRUNCATED).
   * Optional because payloads captured before OI-143 widened the route omit it.
   */
  region_status?: string;
}

/**
 * `documents.meta.extract_gate` — the CITATION_FAIL soft-gate payload
 * (src/km/api/admin.py, session-4 D-1/D-10; `threshold` added by OI-99).
 *
 * A flagged doc stays `status='active'` with its claims KEPT and its
 * `quarantine_code` deliberately NULL — a flag is not a quarantine. Only `code`
 * is guaranteed; `threshold` is absent on pre-OI-99 rows (which is how the two
 * config generations stay distinguishable forever), and the counters are typed
 * optional so a partial payload renders rather than throwing.
 */
export interface ExtractGate {
  code: string;
  citation_fail_rate?: number;
  grounding_failures?: number;
  raw_claims?: number;
  threshold?: number;
}

/** GET /admin/quarantine item. */
export interface QuarantineDoc {
  doc_id: string;
  filename: string;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  status: string;
  quarantine_code: string | null;
  quarantined_at: string | null;
  /** OI-67: the extract-gate flag payload; NULL on every non-flagged row. */
  extract_gate: ExtractGate | null;
  /** OI-67: `extract_gate_advisory` audit timestamp — never a quarantine time. */
  flagged_at: string | null;
  regions: QuarantineRegion[];
  chunk_count: number;
}

/** One failure row in GET /admin/jobs (plan: last 20 failures). */
export interface JobFailure {
  job_id: number;
  stage: string;
  doc_id: string | null;
  error: string;
  attempts: number;
  /** Plan OUTAGE Row 2: the FREE (outage / timeout) claims among `attempts` — display only. */
  outage_requeues: number;
  updated_at: string | null;
}

/** Oldest queued job for a stage (GET /admin/jobs `oldest_queued.<stage>`). */
export interface OldestQueued {
  run_after: string;
  age_seconds: number;
}

/** GET /admin/jobs payload (matches km.api.admin.jobs_monitor). */
export interface AdminJobs {
  /** stage -> status -> count (orchestrator progress() histogram). */
  jobs: Record<string, Record<string, number>>;
  /** stage -> oldest queued run_after + age; stages with no queued jobs absent. */
  oldest_queued: Record<string, OldestQueued>;
  failures: JobFailure[];
  /** Plan OUTAGE Row 2 (H): operator-held documents and their QUEUED jobs per stage (held jobs are
   *  excluded from `oldest_queued`; the histogram's `queued` still counts them). */
  held: AdminJobsHeld;
}

/** GET /admin/jobs `held` (km.orchestrator.core.progress()["held"], the frozen shape). */
export interface AdminJobsHeld {
  documents: number;
  jobs_by_stage: Record<string, number>;
}

// ---------------------------------------------------------------------------
// Review queues + tensions (Wave 4 Task 12; pinned API contract in
// docs/plans/wave-4-claim-layer.md "API contract" + review_items.ref shapes).
// ---------------------------------------------------------------------------

/** The Wave-4 claim-layer review kinds (M4: no `tension`/`page_diff`), plus
 * `attribute_merge` (OI-130, migration 0029) — the attribute-registry
 * counterpart of `entity_merge`. It decides through the SAME
 * `/admin/review/{id}/decide` route but is 409-barred from `/admin/review/batch`
 * (backend `_reject_batched_attribute_merge`): the per-pair preview and the
 * `swap_winner` direction choice are the point. */
export type ReviewKind =
  "entity_provisional" | "entity_merge" | "attribute_proposal" | "attribute_merge" | "supersession";

/** GET /admin/review item (ref is kind-specific — see the plan's ref shapes). */
export interface ReviewItem {
  item_id: string;
  kind: ReviewKind;
  ref: Record<string, unknown>;
  impact: number;
  status: string;
}

/** GET /admin/review/{item_id}/preview — consequence summary (per-kind fields). */
export interface ReviewPreview {
  item_id: string;
  kind: ReviewKind;
  ref: Record<string, unknown>;
  left?: EntityBrief | null;
  right?: EntityBrief | null;
  /** entity_merge only (OI-559): null for a never-re-pointed item. */
  repointed?: RepointFlag | null;
  entity?: EntityBrief | null;
  sample_claims?: ClaimSample[];
  attribute?: AttributeBrief | null;
  value_samples?: string[];
  poles?: TensionPole[];
  /** attribute_merge (OI-130): both registry rows side by side, each side's
   * observed values, and what accepting would move. */
  winner_attribute?: AttributeBrief | null;
  loser_attribute?: AttributeBrief | null;
  winner_value_samples?: string[];
  loser_value_samples?: string[];
  merge_impact?: AttributeMergeImpact;
  /** A {new, old} DOCUMENT supersession on the corpus plane (K3 lane L6, PLAN-W11DEL AL-6.6): what accepting removes
   * (the stored version `old` with its attachments) and the two counts the accept must confirm. */
  replace?: VersionReplacePreview;
}

/** GET /admin/review/{id}/preview `replace` (km.api.review._replace_preview): counts and ids only. */
export interface VersionReplacePreview {
  new: string;
  old: string;
  /** the newer version is HELD (it waits for a direction; rejecting it is refused) */
  held: boolean;
  /** false: the stored version is already gone (accepting removes nothing) */
  old_exists: boolean;
  /** the confirmation's document count: every document that would go, attachments included */
  confirm_documents: number;
  /** the confirmation's passage count over the same documents */
  confirm_passages: number;
  /** OI-1260: the id-set digest of the same documents, sent back with the accept (absent from an older server) */
  confirm_digest?: string | null;
  facts: number;
  relations: number;
  pages_touched: number;
}

/** GET /admin/review/{id}/preview `merge_impact` — the honest blast radius of
 * accepting an attribute_merge: only the LOSER's claims are rebound, and only
 * the entities they touch are re-clustered/re-contradicted. */
export interface AttributeMergeImpact {
  claims_moved: number;
  entities_affected: number;
}

export interface EntityBrief {
  entity_id: string;
  canonical_name: string;
  claim_count: number;
  aliases: string[];
  /** OI-559: the entity's CURRENT status (active | provisional | merged). Optional so a
   * payload from an older API still renders. */
  status?: string;
}

/** OI-559: an entity_merge item the cross-language coalesce re-pointed onto its surviving
 * entity (OI-547) — `right_status_at_filing` is the survivor's status when the item was filed;
 * its status now is the right brief's `status`. */
export interface RepointFlag {
  label: string;
  repointed_from: string;
  right_status_at_filing: string | null;
}

export interface AttributeBrief {
  attribute_id: string;
  canonical_name: string;
  value_type: string;
  canonical_unit: string | null;
  tolerance: Record<string, unknown>;
  status: string;
}

export interface ClaimSample {
  claim_id: string;
  quote: string;
  value_raw: string;
  /** N2 (s147-n2): the stored polarity and the value as a person should read it (a negating fact negated). */
  polarity?: string;
  value_display?: string;
}

export type DecideAction = "accept" | "reject" | "defer";

/**
 * POST /review/{item_id}/publish | /keep response (page_diff queue action).
 * The backend returns a small dict — `publish` carries `page_id`/`rev`, `keep`
 * carries `status`; both echo `item_id`/`action`.
 */
export interface PageDiffActionResult {
  item_id: string;
  action: string;
  page_id?: string;
  rev?: number;
  status?: string;
}

/** A person's record of "these two are different" that his merge met and that still stands: what it does and the
 * command that lifts it, in the server's words (OI-1278, D-2799). */
export interface StandingRecord {
  decision_id: number;
  kind: "stands" | "successor" | "kept_apart";
  message: string;
  command: string;
}

/** POST /admin/review/{item_id}/decide response; `standing_records` only where one stands after an accept. */
export interface DecideResult {
  item_id: string;
  kind: string;
  action: string;
  status: string;
  standing_records?: StandingRecord[];
}

/** POST /admin/review/batch response; `standing_records` only on an accept sent back for one. */
export interface BatchResult {
  decided: string[];
  failed: { item_id: string; error: string; standing_records?: StandingRecord[] }[];
}

/** GET /admin/tensions item. */
export interface Tension {
  tension_id: string;
  ttype: string;
  status: string;
  dismissed_spurious: boolean;
  visibility: string;
  impact: number;
  entity_ids: string[];
  engine_rationale: string;
  needs_reeval: boolean;
  created_at: string | null;
}

/** One pole in GET /admin/tensions/{tension_id}. */
export interface TensionPole {
  claim_id: string;
  quote: string;
  value_raw: string;
  /** N2 (s147-n2): the value as a person should read it (a negating pole negated; two poles never the same). */
  value_display?: string;
  modality: string;
  polarity: string;
  doc_id: string;
  doc_title: string;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  authority_tier: number;
  advisory: boolean;
}

/** GET /admin/tensions/{tension_id} — detail + poles. */
export interface TensionDetail extends Tension {
  poles: TensionPole[];
}

// ---------------------------------------------------------------------------
// Wave 6a — App shell + API contract (Task A1b). Types below mirror
// docs/plans/wave-6a-product-polish.md "Fixed interfaces" verbatim where the
// plan pins field names; where a response shape is described only in prose
// (ingest trends, eval report, weekly report, burn-in), the shape is a
// reasonable inference — flagged in A1b-report.md for the owning backend
// task (B2/B3) to confirm or adjust.
// ---------------------------------------------------------------------------

// --- Browse / entity graph / search (Phase A, entities.py, [user]) ---------

/**
 * GET /entities?q=&entity_class?=&limit= item (Browse landing search/list).
 *
 * NOTE: the backend's `EntitySummary` (src/km/api/entities.py) does NOT return
 * `has_page` — only the `/graph` node shape (`GraphNode`) does. Do not add it
 * here; if the search list ever needs it, that's a backend change, not a type fixup.
 */
export interface EntitySearchHit {
  entity_id: string;
  canonical_name: string;
  entity_class: string;
  entity_type: string;
  claim_count: number;
}

/** GET /entities/{entity_id} — header. */
export interface EntityDetail {
  entity_id: string;
  canonical_name: string;
  entity_class: string;
  entity_type: string;
  description: string | null;
  identifiers: Record<string, unknown>;
  claim_count: number;
  status: string;
  /** The PUBLISHED page; null = the entity opens to its plain view (`/entities/:id`). */
  page_id: string | null;
  /** A merged entity: the one that holds its content now; absent on an older server. */
  survivor_id?: string | null;
}

/** Where a row of GET /entities/{entity_id}/view stands: a document, a passage, and the CANONICAL span in it (null =
 * the passage as a whole). */
export interface ViewPassage {
  doc_id: string;
  doc_title: string;
  display_title?: string;
  chunk_id: string;
  span_start: number | null;
  span_end: number | null;
}

export interface ViewSource extends ViewPassage {
  quote: string;
}

export interface ViewFactSource extends ViewSource {
  claim_id: string;
  language: string;
  /** Unconfirmed: always shown with its mark. */
  advisory: boolean;
}

/** One statement with every passage that makes it. */
export interface ViewFact {
  property: string;
  value: string;
  language: string;
  /** No confirmed source among `sources`. */
  advisory: boolean;
  /** Set on every negating fact: its value alone can read as the opposite. */
  negative_note: string | null;
  sources: ViewFactSource[];
}

export interface ViewRelation {
  predicate: string;
  direction: "out" | "in";
  other_id: string;
  other_name: string;
  sources: ViewSource[];
}

/** GET /entities/{entity_id}/view: what the store holds on an entity, read when asked (no page, no model). */
export interface EntityView {
  entity_id: string;
  canonical_name: string;
  entity_class: string;
  entity_type: string;
  /** Its published page. */
  page_id: string | null;
  /** No published page now, but earlier versions of one are kept. */
  past_page_id: string | null;
  names: (ViewPassage & { name: string })[];
  names_truncated: boolean;
  facts: ViewFact[];
  facts_truncated: boolean;
  relations: ViewRelation[];
  relations_truncated: boolean;
  documents: (ViewPassage & { passages: number })[];
  documents_truncated: boolean;
}

/** One node of GET /entities/{entity_id}/graph. */
export interface EntityGraphNode {
  entity_id: string;
  canonical_name: string;
  entity_class: string;
  entity_type: string;
  claim_count: number;
  has_page: boolean;
}

/** One edge of GET /entities/{entity_id}/graph. */
export interface EntityGraphEdge {
  subj_id: string;
  obj_id: string;
  predicate: string;
  quote: string;
  extraction_conf: number;
}

/** GET /entities/{entity_id}/graph?hops=1|2 payload (invariant 8: SQL-level LIMIT). */
export interface EntityGraph {
  nodes: EntityGraphNode[];
  edges: EntityGraphEdge[];
  truncated: boolean;
}

/**
 * GET /entities/{entity_id}/tensions item.
 *
 * Backend `TensionSummary` (src/km/api/entities.py) is a NARROWER shape than
 * `GET /admin/tensions`'s `Tension` — it omits `dismissed_spurious` (the query
 * filters `NOT dismissed_spurious` server-side, so a dismissed tension never
 * appears here) and `needs_reeval` (not selected at all). Do not reuse `Tension`
 * for this endpoint.
 */
export interface EntityTension {
  tension_id: string;
  ttype: string;
  status: string;
  visibility: string;
  impact: number;
  entity_ids: string[];
  engine_rationale: string;
  created_at: string | null;
}

// --- Tensions adjudication completeness (Phase A, tensions.py, [reviewer]) -

/** Shared result shape for tension adjudication actions (mirrors the
 * existing km.api.tensions.TensionState pydantic model). */
export interface TensionAdjudicationResult {
  tension_id: string;
  status: string;
  dismissed_spurious: boolean;
  visibility: string;
}

/** POST /tensions/{id}/resolve body (extended: rationale + citation). */
export interface ResolveTensionBody {
  rationale: string;
  citation: string;
}

/**
 * POST /tensions/{id}/suppress-attribute response.
 *
 * Field is `attribute_status` (not `status`) — verified against the literal
 * return dict in src/km/api/tensions.py's `suppress_attribute`:
 * `{"tension_id": ..., "attribute_id": ..., "attribute_status": "suppressed"}`.
 */
export interface SuppressAttributeResult {
  tension_id: string;
  attribute_id: string;
  attribute_status: string;
}

/** GET /admin/tensions filter params (ttype?/status? existing; +visibility?/min_impact?). */
export interface TensionsFilter {
  ttype?: string;
  status?: string;
  visibility?: string;
  min_impact?: number;
}

// --- Config / thresholds editor (Phase B, config.py, [admin]) --------------

export type ConfigSource = "db" | "toml";

/** GET /admin/config row. */
export interface ConfigRow {
  key: string;
  value: unknown;
  value_type: string;
  description: string;
  effective_value: unknown;
  updated_by: string | null;
  updated_at: string | null;
  source: ConfigSource;
}

// --- Users / can_adjudicate grant (Phase B, users.py, [admin] — FR-A2/M9) --

/**
 * GET /admin/users item (backend `UserRow` in src/km/api/users.py).
 * `display` is `str | None` server-side (nullable in `km.users`).
 */
export interface AdminUserRow {
  user_id: string;
  display: string | null;
  role: "user" | "admin";
  can_adjudicate: boolean;
  /** Personal User Stores (CONTRACTS C-C 3.4): null or absent = no store. */
  store?: UserStoreSummary | null;
}

/**
 * POST /admin/users/{user_id}/adjudicate response.
 *
 * Backend returns the FULL updated `UserRow` (not a `{user_id, can_adjudicate}`
 * subset) — verified against `set_adjudicate` in src/km/api/users.py.
 */
export type AdjudicateGrantResult = AdminUserRow;

// --- Ingest trends + eval dashboard (Phase B, reports.py, [admin], read-only) --
// Shapes RECONCILED to the real backend (src/km/api/reports.py `ingest_trends`).

/**
 * One `gates` entry of GET /admin/ingest/trends.
 *
 * IMPORTANT for the view (B7): `km.strata_gates` is an upsert-only table (one row
 * per (source_type, language, stage, metric)), so `gates` is the LATEST gate STATE
 * per stratum touched inside the window — NOT a per-week time-series. Only
 * `docs_processed` is a weekly series; `queue_depth` is a live snapshot.
 */
export interface IngestGate {
  source_type: string;
  language: string;
  stage: string;
  metric: string;
  measured: number | null;
  threshold: number | null;
  /** What the MEASUREMENT said. Not the same as "this cell is evidence" — see `marginal`. */
  passing: boolean;
  /**
   * OI-182 margin guard (D-IMPL-240 A3): the row passed, but cleared its bar by less than
   * 0.01, so the claim plane treats the cell as DEGRADED and its claims stay advisory.
   * `passing && !marginal` is the only combination that means "lit". Rendering `passing`
   * alone would show a green gate for a cell the claim plane degrades.
   */
  marginal: boolean;
  /**
   * OI-192 (D-IMPL-240 A4): WHAT INSTRUMENT produced the row, weakest-first —
   * `seed-unevidenced` | `T1-transferred` | `fable-silver-real` | `human-gold`. Every gate
   * row on live km today is `T1-transferred`, i.e. a synthetic reading transferred to a real
   * corpus: a lit cell is not evidence that the stratum's extractions are good.
   */
  trust: string;
  eval_run_id: string | null;
  updated_at: string | null;
}

/** One weekly docs-processed bucket of GET /admin/ingest/trends (`docs_processed`). */
export interface DocsProcessedBucket {
  /** ISO date of the week bucket (date_trunc('week', ingested_at)). */
  week: string;
  source_type: string;
  language: string;
  count: number;
}

/** One `queue_depth.jobs` row (live km.jobs histogram). */
export interface QueueJobDepth {
  stage: string;
  status: string;
  count: number;
}

/** One `queue_depth.review_items` row (live km.review_items histogram). */
export interface QueueReviewDepth {
  kind: string;
  status: string;
  count: number;
}

/** GET /admin/ingest/trends payload (server-aggregated roll-ups; reports.py). */
export interface IngestTrends {
  weeks: number;
  /** ISO timestamp of the clamped window start (now - weeks). */
  window_start: string;
  /** LATEST-state per stratum (upsert table), NOT a time-series — see IngestGate. */
  gates: IngestGate[];
  docs_processed: DocsProcessedBucket[];
  queue_depth: {
    jobs: QueueJobDepth[];
    review_items: QueueReviewDepth[];
  };
  /**
   * OI-35 (silent-degradation-discoverability): true per-section the moment
   * `ROLLUP_ROW_LIMIT` clipped that roll-up. Optional: older mocked fixtures predate the
   * field.
   */
  truncated?: {
    gates: boolean;
    docs_processed: boolean;
    jobs: boolean;
    review_items: boolean;
  };
}

/**
 * GET /admin/eval/runs item (reports.py `list_eval_runs`).
 *
 * The index fields come from `data.get(...)` over each report file, so every field
 * except `run_id` (the file stem) can be null on a malformed report.
 */
export interface EvalRunSummary {
  run_id: string;
  created_at: string | null;
  harness_version: string | null;
  suites: string[];
  config_hash: string | null;
}

/** One evaluated gate inside a suite (evalx `GateResult`). */
export interface EvalGate {
  gate: string;
  metric: string;
  threshold: number;
  measured: number;
  passing: boolean;
  /** null = suite-level gate; else the per-stratum key map. */
  stratum: Record<string, string> | null;
}

/**
 * One suite result inside GET /admin/eval/runs/{run_id} (evalx `SuiteReport`).
 * Keyed by `suite` (NOT `name`); `gold_manifest.content_hash` pinned (M28).
 * `adapter`/`scores` are large and rendered verbatim, so kept permissive.
 */
export interface EvalSuiteResult {
  suite: string;
  gold_manifest: { content_hash: string; [key: string]: unknown };
  adapter: Record<string, unknown>;
  scores: Record<string, unknown>;
  gates: EvalGate[];
  [key: string]: unknown;
}

/** GET /admin/eval/runs/{run_id} — the scored EvalReport JSON, rendered verbatim. */
export interface EvalReport {
  run_id: string;
  created_at: string;
  harness_version: string;
  config_hash: string;
  suites: EvalSuiteResult[];
  [key: string]: unknown;
}

// --- Weekly report + burn-in promotion (Phase B, weekly.py/burnin.py, [admin]) --
// Shapes RECONCILED to the real backend (weekly.py + reports/weekly.py + burnin.py
// + reports/precision.py).

/**
 * The burn-in measurement dict (`BurninMeasurement.as_dict()` in
 * src/km/reports/precision.py). Shared: it is BOTH the base of `/admin/burnin`
 * AND the `payload.tension_precision` block of a weekly report.
 *
 * `precision` is `number | null` — null when the adjudicated sample is empty
 * (0/0 is undefined, not 0.0). Views MUST handle null.
 */
export interface BurninWindow {
  weeks: number;
  min_adjudications: number;
  /** which bound governed the window. */
  basis: "weeks" | "adjudications";
  size: number;
  /** ISO timestamp of the oldest adjudication in the window; null when empty. */
  start: string | null;
}

export interface BurninMeasurement {
  precision: number | null;
  sample_size: number;
  window: BurninWindow;
  threshold: number;
  promotable: boolean;
}

/** GET /admin/reports/weekly item (weekly.py `_meta`; index carries no `payload`). */
export interface WeeklyReportSummary {
  report_id: string;
  report_type: string;
  period_start: string | null;
  period_end: string | null;
  generator_version: string;
  generated_by: string | null;
  created_at: string;
}

/** One `payload.gate_pass_rates.strata` entry (reports/weekly.py). */
export interface WeeklyStratum {
  source_type: string;
  language: string;
  stage: string;
  metric: string;
  measured: number | null;
  threshold: number | null;
  passing: boolean;
}

/** The FR-A3 `payload` body (reports/weekly.py `build_weekly_payload`). */
export interface WeeklyReportBody {
  docs_processed: {
    total: number;
    by_status: Record<string, number>;
  };
  gate_pass_rates: {
    total: number;
    passing: number;
    pass_rate: number | null;
    strata: WeeklyStratum[];
  };
  queue_depths: {
    jobs: Record<string, number>;
    review_items: Record<string, number>;
  };
  /** Same burn-in measurement `/admin/burnin` reports (single formula). */
  tension_precision: BurninMeasurement;
}

/**
 * GET /admin/reports/weekly/{id} AND POST /admin/reports/weekly/generate response
 * — the report metadata PLUS its nested `payload` (weekly.py `get_weekly` /
 * `generate_weekly`). The payload is NOT flattened onto the row.
 */
export interface WeeklyReportPayload extends WeeklyReportSummary {
  payload: WeeklyReportBody;
}

/** One `candidates` entry of GET /admin/burnin (precision.py `promotable_candidates`). */
export interface BurninCandidate {
  tension_id: string;
  ttype: string;
  impact: number;
}

/**
 * GET /admin/burnin payload (addendum #7). The burn-in measurement plus the
 * candidate set the offer would promote. `precision` is nullable and `window`
 * is an OBJECT (see BurninMeasurement / BurninWindow).
 */
export interface BurninStatus extends BurninMeasurement {
  candidates: BurninCandidate[];
  /**
   * OI-35 (silent-degradation-discoverability): true the moment `candidates` hit
   * `CANDIDATES_LIMIT` and was capped. Optional: older mocked fixtures predate the field.
   */
  truncated?: boolean;
}

/** POST /admin/burnin/promote response (burnin.py `burnin_promote`). */
export interface BurninPromoteResult {
  /** tension_ids flipped to visibility='user'. */
  promoted: string[];
  count: number;
  precision: number | null;
  sample_size: number;
}

// --- OI-29 silent-degradation surface (api/degradations.py) ----------------
//
// The frontend renders the SAME catalog `km status` and `km degradations` render
// (`km.common.degradations.registry` → `report.build_report`), so a degradation class
// added once appears in all three and can never be visible in one surface and invisible
// in another. That is the whole point of the epic — do not reshape this payload in the
// client; if a field is missing, it is missing from the catalog.

/**
 * A class's POSTURE right now. `unsurfaced` is not `ok`: it means the class is
 * inventoried but nothing measures it yet, and rendering it green would be the lie the
 * surface exists to stop telling.
 */
export type DegradationPosture = "ok" | "warn" | "fail" | "unsurfaced";

/** The WORST posture a class may ever render on a line of its own (design §5.1). `accepted` = signed-off risk.
 * A member of a SPLIT event line (OI-956, `posture_scope: "class"`) is clamped by the LINE's ceiling instead, so it can
 * read above its own tier — exactly what the shared line showed before the split. */
export type DegradationTier = "info" | "warn" | "fail" | "accepted";

/** Ledger facts for an event-shaped class in the window. Absent when it never fired. */
export interface DegradationEvents {
  /** LOWER BOUND — the writer throttles per class and N workers multiply markers. */
  n: number;
  last_ts: string | null;
  worst_severity: "info" | "warn" | "fail" | null;
  /** >0 ⇒ the ledger is INCOMPLETE for this window (design §3.5). */
  dropped_since_last: number;
}

/** One row of GET /admin/degradations. */
export interface DegradationClass {
  id: string;
  plane: string;
  /** E = event-shaped (ledger) · S = state-shaped (its own table) · N = persists nothing. */
  shape: "E" | "S" | "N";
  title: string;
  tier: DegradationTier;
  posture: DegradationPosture;
  /** null = no probe registered; false = the probe FAILED and the posture is UNKNOWN. */
  probe_ok: boolean | null;
  detail: string;
  value: Record<string, unknown>;
  oi: string | null;
  label: string | null;
  throttled: boolean;
  /** "if I do not trust this line, what do I go look at?" */
  persists: string;
  surfaced_by: string | null;
  covers: string[];
  covered_by: string | null;
  note: string;
  /** ACCEPTED tier only: the sign-off and its END CONDITION, carried as data (§5.3). */
  dimpl: string | null;
  expires: string | null;
  sign_off_expired: boolean;
  reversal_triggers: string[];
  evidence: string | null;
  detail_url: string;
  /** Ledger COUNTS for the window (the drill-down's `events` is the row list — two shapes,
   * two names, so a client can never render a count where it expected a list). */
  event_summary?: DegradationEvents;
  /** Set when another class's probe renders this one (one line, several classes). */
  rendered_by?: string;
}

/** GET /admin/degradations. */
export interface DegradationsReport {
  window_hours: number;
  generated_at: string;
  /** Always true: every count here is throttled, so none of them may be shown as exact. */
  counts_are_lower_bounds: boolean;
  summary: {
    classes: number;
    fail: number;
    warn: number;
    ok: number;
    unsurfaced: number;
    probes_failed: number;
    ledger_writes_lost: number;
  };
  classes: DegradationClass[];
}

/** One ledger row of GET /admin/degradations/{class_id}. */
export interface DegradationEvent {
  id: number;
  ts: string;
  class: string;
  plane: string;
  severity: "info" | "warn" | "fail";
  subject_type: string | null;
  subject_id: string | null;
  oi: string | null;
  detail: Record<string, unknown>;
  dropped_since_last: number;
}

/** GET /admin/degradations/{class_id}: the class plus its ledger tail (empty when S-shaped). */
export interface DegradationClassDetail extends DegradationClass {
  window_hours: number;
  events: DegradationEvent[];
}

// ---------------------------------------------------------------------------
// E7 — OI-238 self-health snapshot + OI-241 human-vs-human disagreements.
//
// Both surfaces are READ-ONLY in the UI by ruling (D-IMPL-200 r5): the health
// engine detects/records/notifies and NEVER acts, so every lever it carries is
// rendered as a documented command for the administrator to run deliberately,
// never as a button the page can press. The only write the UI makes anywhere in
// E7 is the disagreement SETTLE post, and that endpoint writes an audit marker
// only — it moves no entities.
// ---------------------------------------------------------------------------

export type HealthStatus = "OK" | "WARN" | "FAIL" | "UNKNOWN";

/** One registry check as persisted in the newest `health.snapshot` row. */
export interface HealthCheck {
  check_id: string;
  plane: string;
  status: HealthStatus;
  /** Free-shaped per check — rendered as evidence, never interpreted. */
  measured: Record<string, unknown>;
  /** The query/probe identity that produced `measured` ("what do I go look at?"). */
  evidence: string;
  /** Lever id in `health/levers.py`; empty when the check has no undo. */
  undo_hint: string;
}

/** An undo affordance: a DOCUMENTED command, never an action the UI performs. */
export interface HealthLever {
  id: string;
  title: string;
  command: string;
  /** How to reverse the command itself (may be empty when the lever is its own undo). */
  undo: string;
}

/** An open alert (derived newest-row-per-check_id; the store is append-only). */
export interface HealthAlert {
  check_id: string;
  kind: string;
  first_seen: string;
  last_seen: string;
  detail: Record<string, unknown>;
  levers: HealthLever[];
}

/** GET /api/health — the newest PERSISTED snapshot; the GET never runs checks. */
export interface HealthSnapshotResponse {
  /** null when no snapshot has ever been written (`km health` has not run). */
  snapshot_ts: string | null;
  checks: HealthCheck[];
  alerts_open: HealthAlert[];
}

/** Audit-log row ids as carried by the disagreement payload (bigint or uuid). */
export type AuditRef = string | number;

export interface DisagreementEntityRef {
  id: string;
  name: string;
}

export interface DisagreementMachineDecision {
  campaign: string;
  actor: string;
  decided_at: string;
  effect: string;
  audit_ids: AuditRef[];
}

export interface DisagreementHumanDecision {
  actor: string;
  decided_at: string;
  action: string;
  audit_ids: AuditRef[];
}

export interface DisagreementQa {
  sitter: string;
  ts: string;
}

/** OI-461: which plane the disagreement belongs to (script + configuration sha). */
export interface DisagreementScope {
  pair_script: string;
  config_sha: string;
  /** `han@eae06ae2d6b5`; `-` stands for "none recorded". */
  label: string;
  /** False for a lifted (e.g. Han) sitting or a foreign sha — NOT an en/ru certified row. */
  certified_scope: boolean;
}

/** One `refused:human_decided` QA verdict = a machine decision a human overrode. */
export interface Disagreement {
  verdict_id: string;
  item_id: string;
  entity_a: DisagreementEntityRef;
  entity_b: DisagreementEntityRef;
  machine_decision: DisagreementMachineDecision;
  human_decision: DisagreementHumanDecision;
  qa: DisagreementQa;
  /** Optional so an older API build still type-checks the page. */
  scope?: DisagreementScope;
  settled: boolean;
}

/** GET /api/adjudication/disagreements. */
export interface DisagreementsResponse {
  items: Disagreement[];
}

// ---------------------------------------------------------------------------
// Session 138 UI overhaul — lane L-B backend contract (plan PLAN-UI-r1 §6 B1-B9 + r2 folds).
// Types-only; the thin fetch wrappers live in ./endpoints.ts.
// ---------------------------------------------------------------------------

/**
 * `post_check.coverage` — the machine-written coverage ledger (ids + counts, never titles).
 * `cov-v1` = tier 3 did not run; `cov-v2` = tier 3 ran (adds `summarised_by_map` and, since
 * session 138 B5, `checked_not_kept`: documents the tier-3 map pass READ that kept nothing and are
 * in no other bucket). `pages_shipped` / `best_score` / `tau` (B5) are present when the answer was
 * grounded in knowledge pages with no document passage over the relevance floor.
 */
export interface CoverageRecord {
  definitions: string;
  used: string[];
  summarised: string[];
  not_read: string[];
  pool_passages: number;
  pool_documents: number;
  summarised_by_map?: string[];
  checked_not_kept?: string[];
  pages_shipped?: number;
  best_score?: number | null;
  tau?: number | null;
}

/**
 * How `TraceAnswer.citations` was obtained:
 *  - `persisted`: the exact delivered list, stored on the answer row (km.answers.citations,
 *    migration 0062) — every answer composed after the B1 deploy.
 *  - `reconstructed`: a pre-0062 answer whose delivered list is provably rebuildable (no context
 *    trim, no shipped tier-3 digest, no claim-table row) — rebuilt in DELIVERED numbering.
 *  - `not_reconstructible`: a pre-0062 answer that is not; `citations` is null and the UI must say
 *    so visibly (render `[n]` as plain marks).
 */
export type CitationsReason = "persisted" | "reconstructed" | "not_reconstructible";

/** Selected fields of `km.answers.post_check` (the pipeline's record; open — more keys exist). */
export interface AnswerPostCheck {
  empty_selection?: boolean;
  synthesis?: boolean;
  ok?: boolean;
  citation_ok?: boolean;
  zero_assertion?: boolean;
  page_only?: boolean;
  tension_ok?: boolean;
  attempts?: number;
  unresolved_refs?: number[];
  uncited_sentences?: string[];
  context_trim?: Record<string, unknown>;
  tier3?: Record<string, unknown>;
  coverage?: CoverageRecord;
  answer_language?: Record<string, unknown>;
  [key: string]: unknown;
}

/** GET /traces/{id} `answer` block (B1). Access: the trace's own user or an admin (404 otherwise). */
export interface TraceAnswer {
  answer_id: string;
  /** The persisted markdown, exactly as delivered (coverage line included when one was appended). */
  markdown: string;
  /** Derived from post_check by the backend's terminal-status precedence (exact for every path). */
  status: AnswerStatus;
  /** The language READ off the delivered text (P14), not the request. */
  answer_language: string;
  /** "auto" or the explicitly chosen answer language (B4); "auto" on every pre-B4 answer. */
  answer_language_requested: string;
  created_at: string;
  composer_version: string;
  coverage: CoverageRecord | null;
  /** Delivered citations in DELIVERED numbering (same shapes as AskFinal.citations), or null. */
  citations: Citation[] | null;
  citations_reason: CitationsReason;
  tensions_rendered: string[];
  post_check: AnswerPostCheck | null;
  /** R-147-23: the cited pictures, derived when served (same numbering as `citations`); absent on an older server. */
  pictures?: AnswerPicture[];
  display_titles?: DisplayTitles;
}

/** GET /traces?mine=1&limit=N item (B2): the caller's recent questions, newest first (limit <= 100). */
export interface RecentTrace {
  trace_id: string;
  ts: string;
  query: string;
  /** false when the trace has no answer row (grey it out). */
  has_answer: boolean;
}

/** GET /saved item (B3 / OI-784): a named saved answer, keyed by (user, trace). Newest first. */
export interface SavedAnswer {
  trace_id: string;
  name: string;
  created_at: string;
  query: string;
  ts: string;
  has_answer: boolean;
}

/** POST /saved body. 409 when already saved (rename with PATCH); 404 for a trace the caller cannot see. */
export interface SaveAnswerBody {
  trace_id: string;
  /** 1..200 characters, trimmed. */
  name: string;
}

/** PATCH /saved/{trace_id} body. */
export interface RenameSavedBody {
  name: string;
}

/** DELETE /saved/{trace_id} response. */
export interface DeleteSavedResult {
  deleted: boolean;
}

/** One supported answer language (B4). */
export interface AnswerLanguage {
  code: string;
  /** English name, e.g. "Russian". */
  name: string;
  /** Endonym, e.g. "Русский". */
  native: string;
  /** The registry's script direction (LanguageSpec.direction; Farsi lane L-ACT backend half). Absent on an
   * older backend: the UI then renders that language with dir="auto" (components/bidi.ts). */
  direction?: "ltr" | "rtl";
}

/** GET /ask/languages (B4): "auto" (= the query's language, today's behaviour) + the supported set,
 * derived in code (the intersection of the composer, coverage and empty-answer language tables). */
export interface AnswerLanguages {
  default: "auto";
  languages: AnswerLanguage[];
  /** Session 141 (API-CONTRACT §1, v1.3 §7): sent as `true` only when `[conversation].enabled`; ABSENT when the lever
   * is off (today's body byte for byte) or on a pre-141 server. Anything but `true` = render the single-turn page. */
  conversations?: boolean;
}

/** POST /ask body. `answer_language` omitted or "auto" = today's behaviour byte for byte; otherwise a
 * code from GET /ask/languages (422 for any other value).
 *
 * Session 141 (API-CONTRACT §2): the three conversation fields are optional; with the lever off ANY of them is a 422
 * `{"detail": "conversations are not enabled"}`. `conversation_id` null/absent + lever on = a new conversation (turn 0,
 * kind `initial`); `retry_of_trace_id` = a new attempt of that (last) turn; `action: "consolidate"` = a consolidated
 * turn, and only then may `query` be "". A 409 `{detail, trace_id}` means a turn of the conversation is still running. */
export interface AskRequestBody {
  query: string;
  answer_language?: string;
  conversation_id?: string | null;
  retry_of_trace_id?: string | null;
  action?: AskAction | null;
  /** R-141-25 (API-CONTRACT 1.5 §9): "continue" = the user chose "Continue in this thread" after a pause. */
  topic_switch_choice?: "continue" | null;
}

// ---------------------------------------------------------------------------
// Conversational Ask (session 141, R-141-1; docs/plans/session-141/conv-ask/API-CONTRACT.md §1-§3). TYPES ONLY:
// everything behind them is DARK while `[conversation].enabled` is false (GET /ask/languages says so).
// ---------------------------------------------------------------------------

/** POST /ask `action`: absent/null = an ordinary turn. */
export type AskAction = "consolidate";

/** `km.retrieval_traces.turn_kind` (DESIGN §6.3). */
export type TurnKind = "initial" | "drilldown" | "new_aspect" | "reshape" | "consolidated";

/** What the follow-up interpreter may answer (DESIGN §6.2). */
export type InterpretationKind = "drilldown" | "new_aspect" | "reshape";

/** Additional progress stages a conversation turn emits (the vocabulary stays OPEN, see AskProgress). */
export type ConversationProgressStage = "interpreting" | "outlining" | "writing_section";

/** A `writing_section` progress frame carries which section of how many. */
export interface AskProgressSection extends AskProgress {
  stage: "writing_section";
  section: number;
  of: number;
}

/** `interpretation` SSE event payload — follow-ups only, emitted before `retrieving`. `degraded` = the interpreter's
 * reply was unusable and the turn ran as a new aspect (degradation conversation.interpreter_failed). */
export interface AskInterpretation {
  kind: InterpretationKind;
  standalone_query: string;
  focus_cites: number[];
  focus_turn: number | null;
  correction: boolean;
  degraded: boolean;
}

/** R-141-21 (API-CONTRACT v1.4 §8): the `notice` SSE event / `AskFinal.notice` — advice beside the answer, never
 * instead of it. `message` is plain text in the answer language, written by the server; `language` names it. */
export interface TurnNotice {
  kind: "topic_switch";
  message: string;
  language?: string;
}

/** R-141-25 (API-CONTRACT 1.5 §9): the TERMINAL `topic_switch_choice` event — the server read a topic switch and
 * processed nothing past the interpreter; the turn is not part of the thread until the user chooses. */
export interface TopicSwitchChoiceEvent {
  conversation_id: string;
  turn_index: number;
  query: string;
  notice: TurnNotice;
  choices: Array<"continue" | "new_chat">;
  /** The trace a paused RETRY retried (null for a new turn): "continue" sends it back (Fable r1 m3). */
  retry_of_trace_id?: string | null;
}

/** R-141-26 (API-CONTRACT 1.5 §9): the `title` event — the conversation's generated title (may follow `final`). */
export interface ConversationTitleEvent {
  conversation_id: string;
  title: string;
}

/** `turn_context.interpretation` as GET /conversations/{id} returns it: the event's keys plus (v1.4 §8) the
 * stored `topic_switch` flag and, when it is true, the `notice` the turn sent. Older turns carry neither. */
export interface StoredInterpretation extends AskInterpretation {
  topic_switch?: boolean;
  notice?: TurnNotice;
}

/** One source first delivered by a turn (`AskFinal.sources_added`): the global number plus the cite payload. */
export type ConversationSourceAdded = { cite_n: number } & (
  Partial<CitationPoint> | Partial<CitationSynth> | Partial<CitationClaimRow>
) &
  Record<string, unknown>;

/** GET /conversations item. `materialised: false` rows are pre-0063 single traces (km.conversation_list_v): their
 * `conversation_id` is null and they carry `trace_id` instead. */
export interface ConversationSummary {
  conversation_id: string | null;
  trace_id?: string;
  title: string;
  created_at: string;
  updated_at: string;
  turns: number;
  starred: boolean;
  archived: boolean;
  materialised: boolean;
}

/** Query of GET /conversations (`mine=false` is admin-only, 403 otherwise; limit 1..100). */
export interface ConversationListQuery {
  archived?: boolean;
  starred?: boolean;
  limit?: number;
  mine?: boolean;
}

/** The conversation object (GET /conversations/{id} `conversation`, and the PATCH response). */
export interface Conversation {
  conversation_id: string;
  title: string;
  answer_language: string | null;
  starred: boolean;
  archived: boolean;
  created_at: string;
  updated_at: string;
}

/** `km.conversation_sources.kind` (DESIGN §5.3). */
export type ConversationSourceKind = "chunk" | "page" | "claim_row";

/** One conversation-global numbered source. `available: false` = it no longer resolves ("source no longer
 * available"). `rev` is the page revision (pages only). `payload` is the stored cite payload (same shapes as
 * AskFinal.citations). */
export interface ConversationSource {
  cite_n: number;
  kind: ConversationSourceKind;
  ref_id: string;
  rev: number | null;
  first_trace_id: string | null;
  available: boolean;
  payload: Citation | Record<string, unknown>;
}

/** One visible turn of GET /conversations/{id}. `attempts` = how many attempts the turn has (the visible one is the
 * latest); `answer` is today's TraceAnswer, or null (no answer row, or the turn failed: see `turn_error`). */
export interface ConversationTurn {
  trace_id: string;
  turn_index: number;
  attempt: number;
  turn_kind: TurnKind;
  user_text: string;
  standalone_query: string | null;
  interpretation: StoredInterpretation | null;
  finished_at: string | null;
  turn_error: string | null;
  interrupted: boolean;
  answer: TraceAnswer | null;
  attempts: number;
}

/** GET /conversations/{id}. `kb_changed` = the knowledge base moved since the conversation's stored marker
 * (DESIGN §6.6) — show the notice. */
export interface ConversationDetail {
  conversation: Conversation;
  kb_changed: boolean;
  sources: ConversationSource[];
  turns: ConversationTurn[];
  display_titles?: DisplayTitles;
}

/** PATCH /conversations/{id} body (owner only); every field optional. Returns the Conversation object. */
export interface ConversationPatch {
  title?: string;
  starred?: boolean;
  archived?: boolean;
  answer_language?: string | null;
}

/** One source of a page assertion marker (B6 / OI-776): a claim, or a relation (OI-1391) -> its exact raw span. */
export interface PageSource {
  /** null on a relation's row, which has `relation_id`. */
  claim_id: string | null;
  relation_id?: string;
  cluster_id: string | null;
  /** The cluster's primary claim (listed first). */
  primary: boolean;
  /** An advisory (unverified-strata) claim — mark it. */
  advisory: boolean;
  doc_id: string;
  doc_title: string;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  chunk_id: string | null;
  /** CANONICAL-frame span of the claim; open it with GET /chunks/{chunk_id}/view?span_start=&span_end=. */
  span_start: number;
  span_end: number;
  /** The claim's verbatim quote (a short excerpt; never the whole chunk). */
  excerpt: string;
  language: string | null;
  page: number | null;
}

/** GET /pages/{page_id}/sources?marker=c:<cluster_id>|claim:<claim_id>|rel:<relation_id> (B6). Superseded claims are
 * excluded; at most `limit` rows (truncated says more exist). */
export interface PageSources {
  page_id: string;
  marker: string;
  sources: PageSource[];
  truncated: boolean;
  /** W11-DEL D-04 (DEL-6's D-8): the marker's fact or cluster is no longer in the store (`sources` is then empty);
   * false when there are rows, or the rows are only superseded ones. Absent on an older server. */
  gone?: boolean;
}

/** GET /answers/{trace_id}/sources?marker= (session 138 L-FIX, review m9): the same rows for a marker in an answer. */
export interface AnswerSources {
  trace_id: string;
  marker: string;
  sources: PageSource[];
  truncated: boolean;
  /** W11-DEL D-04 (DEL-6's D-8): as PageSources.gone. */
  gone?: boolean;
}

/** GET /admin/answer-stats?days=N (B7 / OI-778): post-check outcomes over a window (admin only). */
export interface AdminAnswerStats {
  days: number;
  since: string;
  total: number;
  by_status: Record<AnswerStatus, number>;
  /** Reason -> answers count (an answer can carry several): unresolved_citation, uncited_sentence,
   * zero_assertion, tension_appended, page_only, context_trim, empty_selection,
   * synthesis_context_overflow, regenerated. */
  reasons: Record<string, number>;
  /** Answers whose draft failed and was regenerated (attempts == 2). */
  regenerated: number;
  /** Per-day totals, oldest first. */
  per_day: { day: string; total: number; flagged: number; replaced: number }[];
  /** true when the window held more than the bounded read (the newest 50,000 answers are counted). */
  truncated: boolean;
}

/** GET /answers/verify/config (B8). `enabled=false` when deploy/local/verify.toml is absent. */
export interface VerifyConfig {
  enabled: boolean;
  /** true -> show "sends the question, answer and cited passages to <provider> outside your network". */
  external: boolean;
  provider: string | null;
  include_sources: boolean;
}

/** verifier-v1 (session 138) per-claim label — kept to render rows stored before verifier-v2. */
export type VerifyVerdictLabel = "supported" | "unsupported" | "contradicted" | "unverifiable";

/** verifier-v2 (session 139): is the claim factually accurate? */
export type VerifyAccuracy = "yes" | "no" | "indeterminate";
/** Why an accuracy is indeterminate: sources disagree, or the verifier has no reliable knowledge. */
export type VerifyIndeterminateReason = "disputed" | "unknown";
/** verifier-v2: is the claim relevant to the question? */
export type VerifyRelevance = "yes" | "tangential" | "no";

/** One per-claim verdict of a second opinion. verifier-v2 rows carry `accuracy` + `relevance`; verifier-v1 rows
 * carry `verdict` + `note`. */
export interface VerifyVerdict {
  claim: string;
  /** The answer's [n] markers the claim carried. */
  cite_ids: number[];
  accuracy?: VerifyAccuracy;
  /** The correct information, present only when accuracy is "no". */
  correction?: string | null;
  indeterminate_reason?: VerifyIndeterminateReason | null;
  accuracy_note?: string;
  /** null when the verifier gave no valid relevance label. */
  relevance?: VerifyRelevance | null;
  relevance_note?: string;
  /** verifier-v1 only. */
  verdict?: VerifyVerdictLabel;
  note?: string;
}

/** POST /answers/{trace_id}/verify (admin) and GET /answers/{trace_id}/verifications items (B8).
 * Render as "Second opinion from <provider> (<engine_identity>)" — never "verified". */
export interface VerificationResult {
  verification_id: string;
  trace_id: string;
  created_at: string;
  actor: string;
  alias: string;
  /** The gateway-reported model identity, verbatim. */
  engine_identity: string | null;
  external: boolean;
  provider: string | null;
  include_sources: boolean;
  verdicts: VerifyVerdict[];
  /** The verifier's one-paragraph overall judgement, or null. */
  summary: string | null;
  /** true when the verifier's reply could not be parsed into verdicts (`summary` then carries a note). */
  parse_error: boolean;
  /** Set when sources were configured but none could be sent (L-FIX, backend MAJOR-2): the verifier then judged
   * the answer alone. "not_reconstructible" | "no_citations" | "no_resolvable_citations"; null otherwise. */
  sources_omitted_reason?: string | null;
  /** The prompt the row was judged under: "verifier-v2" (accuracy + relevance) or "verifier-v1" (legacy). */
  schema?: string;
}

// ---------------------------------------------------------------------------
// W11-DEL: DEL-6's documents routes (src/km/api/admin.py; its contract fragment DEL7-api-contract.txt), read by ONE
// module, api/removal.ts. The record shapes are the routes' JSON, field for field (ids, counts, times and class tokens;
// the list's file name and title are the only names).
// ---------------------------------------------------------------------------

/** The removal's own state, as every documents route reports it (km.toml [removal] and the registry's rules). */
export interface RemovalSettings {
  /** [removal].enabled: off = the list is read-only and every act refuses (the version direction included). */
  enabled: boolean;
  /** [removal].max_batch: the most documents one request may name. */
  max_batch: number;
  /** The tables whose removal rule is not merged yet: while any is named, every act refuses (pending_rules). */
  pending_rules: string[];
}

/** km.removal.versions.WaitingVersion as a list row carries it (`waiting`): a newer version that waits for a person. */
export interface WaitingInfo {
  /** the stored version a REPLACE would remove NOW; null when that is gone */
  old: string | null;
  /** false: filed with the hold off, the newer version is already processed */
  held: boolean;
  item_id: string | null;
  /** the stored version came LATER than this one: to replace it is to go back */
  overtaken: boolean;
  arrived: string;
}

/** GET /admin/documents row: one document of the SHARED store. */
export interface AdminDocument {
  doc_id: string;
  filename: string | null;
  /** documents.title, the name the model reads (normally null: the file name is shown) */
  title: string | null;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  status: string | null;
  source_type: string | null;
  language: string | null;
  ingested_at: string | null;
  /** passages (drop markers excluded) */
  passages: number;
  /** the stored version this one replaced (by machine, with the hold off, or by a person's REPLACE) */
  supersedes: string | null;
  /** the later version this one is kept beside (a person's KEEP BESIDE) */
  version_kept_of: string | null;
  /** set when this document is a newer version that waits for a person (held, or already processed) */
  waiting: WaitingInfo | null;
}

/** GET /admin/documents?q=&status=&held=&offset=&limit= */
export interface AdminDocumentList {
  documents: AdminDocument[];
  total: number;
  offset: number;
  limit: number;
  removal: RemovalSettings;
}

/** A version that waits, as the screen shows it: its list row's id and names with the row's `waiting`. */
export interface WaitingVersion extends WaitingInfo {
  /** the newer version */
  doc_id: string;
  title: string | null;
  /** R-147-197: the document's stored title, when it has one that is shown; absent otherwise. */
  display_title?: string;
  filename: string | null;
}

/** km.removal.preview.DocumentPreview */
export interface RemovalDocumentPreview {
  doc_id: string;
  exists: boolean;
  /** the documents that would go: attachment children first, the requested one last */
  unit: string[];
  passages: number;
  facts: number;
  relations: number;
  pages_touched: number;
  entities_touched: number;
  /** CD-4: a RUNNING job refuses the removal of this document; queued jobs go with it */
  running_jobs: number;
  queued_jobs: number;
}

/** POST /admin/documents/preview */
export interface RemovalPreview {
  documents: RemovalDocumentPreview[];
  /** the confirmation's document count (attachments included, each once): sent back with the removal */
  confirm_documents: number;
  /** the confirmation's passage count over the same documents: sent back with the removal */
  confirm_passages: number;
  /** OI-1260: the id-set digest of the same documents: sent back with the removal (absent from an older server) */
  confirm_digest?: string | null;
  removal: RemovalSettings;
}

/** km.removal.contract.Outcome (changed_since_confirmed: OI-1260, the document's unit read again under its locks holds
 * more than was confirmed, or its passages moved; refused, nothing of it changed) */
export type RemovalOutcome =
  | "removed"
  | "not_found"
  | "removed_with_parent"
  | "busy"
  | "lock_timeout"
  | "failed"
  | "changed_since_confirmed";

/** km.removal.contract.BatchRefusal: why a whole request was refused before any document was touched. */
export type RemovalRefusal =
  | "removal_disabled"
  | "pending_rules"
  | "over_batch_cap"
  | "empty_request"
  | "flip_order"
  | "stale_confirmation"
  | "file_roots_refused"
  | "derived_tree_unclassified";

/** One word for a document's file step (km.api.admin.file_step_state). */
export type RemovalFileState = "done" | "resubmitted" | "abandoned" | "refused" | "pending";

/** km.removal.contract.FileStep (DEL-6's file_step_json) */
export interface RemovalFileStep {
  state: RemovalFileState;
  removed: Record<string, number>;
  /** a CLASS name when the step failed, was refused or was abandoned */
  error: string | null;
  problem_count: number;
  resubmitted: boolean;
  /** no stored copy was found: a flag, not an error */
  raw_missing: boolean;
  audit_id: number | null;
}

/** km.removal.contract.DocumentResult */
export interface RemovalDocumentResult {
  doc_id: string;
  outcome: RemovalOutcome;
  sha256: string | null;
  counts: Record<string, number>;
  /** the requested document when this one is an attachment child removed with it */
  parent: string | null;
  files: RemovalFileStep | null;
  audit_id: number | null;
  /** a CLASS of failure, never a message */
  reason: string | null;
}

/** An earlier removal's file step the server finished first. */
export interface RemovalEarlierFileStep {
  remove_audit_id: number;
  doc_id: string;
  sha256: string;
  files: RemovalFileStep;
}

/** POST /admin/documents/remove 200: one result a document (a child removed with it included). A whole-request
 * refusal is never a 200: it is a 409 / 422 whose `detail` is the RemovalRefusal token. */
export interface RemovalBatchResult {
  documents: RemovalDocumentResult[];
  by_outcome: Partial<Record<RemovalOutcome, number>>;
  earlier_file_steps: RemovalEarlierFileStep[];
}

/** km.removal.versions.Direction: R-147-70's one admin-screen choice. */
export type VersionDirection = "replace" | "keep_beside" | "discard";

/** km.removal.versions.DirectionOutcome */
export type VersionDirectionOutcome =
  "done" | "not_waiting" | "stale" | "not_possible" | "removal_refused" | "lock_timeout";

/** The removal a direction ran (REPLACE of a stored version, DISCARD), as the direction's answer carries it. */
export interface VersionDirectionRemoval extends RemovalBatchResult {
  refused: RemovalRefusal | null;
  refused_detail: string[];
}

/** POST /admin/documents/{doc_id}/direct: the 200 (outcome done) and, with `detail` = the outcome, the 409 / 503 body
 * of a direction that was not done. */
export interface VersionDirectionResult {
  doc_id: string;
  direction: VersionDirection;
  outcome: VersionDirectionOutcome;
  old: string | null;
  audit_id: number | null;
  removal: VersionDirectionRemoval | null;
  /** STALE only: the version as it waits now (null: it no longer waits) */
  waiting?: WaitingInfo | null;
}
