// Pure derivations over a GET /traces/{id} payload for the Inspector's retrieval story
// (session 138 lane L-I, plan PLAN-UI-r1 §4). Everything here reads the stored trace and the
// answer's post_check as they are; nothing is inferred that the trace does not record.
import type { AnswerPostCheck, Citation, CoverageRecord, TraceRow } from "../../api/types";

/** One `selected` entry as stored. The pinned chunk rows carry chunk_id/cite_id/rerank_score;
 * the synthesis path appends tagged page and tension rows (src/km/retrieval/trace.py). */
interface SelectedRaw {
  chunk_id?: string;
  cite_id?: number;
  rerank_score?: number;
  kind?: string;
  page_id?: string;
  title?: string;
  tension_id?: string;
}

export type PassageState = "delivered" | "above" | "below";

export interface RerankPoint {
  chunkId: string;
  score: number;
  /** 1-based rank in score order (descending). */
  rank: number;
  state: PassageState;
}

export interface ArmSummary {
  name: string;
  count: number;
  ms: number | null;
}

export interface TraceModel {
  tau: number;
  keepTop: number;
  kept: number;
  points: RerankPoint[];
  delivered: number;
  /** Above the floor but not delivered (cut by keep_top). */
  aboveNotDelivered: number;
  aboveFloor: number;
  belowFloor: number;
  bestScore: number | null;
  arms: ArmSummary[];
  /** Distinct passages across every arm's list. */
  armUnion: number;
  fusedCount: number;
  rerankCount: number;
  pages: { pageId: string; title: string }[];
  tensions: number;
  /** Chunk rows of `selected` (retrieval numbering 1..C). */
  selectedChunks: { chunkId: string; citeId: number; score: number }[];
  /** chunk_id -> rerank score, for every scored passage. */
  scoreByChunk: Map<string, number>;
}

function num(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

export function buildTraceModel(trace: TraceRow): TraceModel {
  const { stages } = trace;
  const tau = num(stages.cutoff?.tau) ?? 0;
  const keepTop = num(stages.cutoff?.keep_top) ?? 0;
  const kept = num(stages.cutoff?.kept) ?? 0;
  const selected = (trace.selected ?? []) as unknown as SelectedRaw[];

  const selectedChunks = selected
    .filter((s) => typeof s.chunk_id === "string" && s.kind === undefined)
    .map((s) => ({
      chunkId: s.chunk_id as string,
      citeId: num(s.cite_id) ?? 0,
      score: num(s.rerank_score) ?? 0,
    }));
  const deliveredIds = new Set(selectedChunks.map((s) => s.chunkId));
  const pages = selected
    .filter((s) => s.kind === "page" && typeof s.page_id === "string")
    .map((s) => ({ pageId: s.page_id as string, title: s.title ?? "untitled page" }));
  const tensions = selected.filter((s) => s.kind === "tension").length;

  const sorted = [...(stages.rerank ?? [])].sort((a, b) => b.score - a.score);
  const points: RerankPoint[] = sorted.map((r, i) => ({
    chunkId: r.chunk_id,
    score: r.score,
    rank: i + 1,
    state: deliveredIds.has(r.chunk_id) ? "delivered" : r.score >= tau ? "above" : "below",
  }));
  const scoreByChunk = new Map(sorted.map((r) => [r.chunk_id, r.score]));

  const arms: ArmSummary[] = Object.entries(stages.arms ?? {}).map(([name, list]) => ({
    name,
    count: list.length,
    ms: num(stages.timings_ms?.[name]),
  }));
  const union = new Set<string>();
  for (const list of Object.values(stages.arms ?? {})) for (const c of list) union.add(c.chunk_id);

  const aboveFloor = points.filter((p) => p.score >= tau).length;
  return {
    tau,
    keepTop,
    kept,
    points,
    delivered: points.filter((p) => p.state === "delivered").length,
    aboveNotDelivered: points.filter((p) => p.state === "above").length,
    aboveFloor,
    belowFloor: points.length - aboveFloor,
    bestScore: points.length > 0 ? points[0].score : null,
    arms,
    armUnion: union.size,
    fusedCount: (stages.fusion ?? []).length,
    rerankCount: points.length,
    pages,
    tensions,
    selectedChunks,
    scoreByChunk,
  };
}

// ------------------------------------------------------------------ delivered context

export interface DeliveredItem {
  citeId: number;
  kind: "page" | "passage" | "claim" | "other";
  title: string;
  /** R-147-197: the document's stored title (the trace itself names what the model saw: `title`). */
  displayTitle?: string;
  /** chunk id for passages / claim rows, page id for pages. */
  refId: string | null;
  score: number | null;
}

/** The delivered context in DELIVERED numbering, from the answer's citations. */
export function deliveredFromCitations(
  citations: Citation[],
  scoreByChunk: Map<string, number>,
): DeliveredItem[] {
  return citations.map((c) => {
    if (!("kind" in c)) {
      return {
        citeId: c.cite_id,
        kind: "passage",
        title: c.doc_title,
        ...(c.display_title ? { displayTitle: c.display_title } : {}),
        refId: c.chunk_id,
        score: scoreByChunk.get(c.chunk_id) ?? null,
      };
    }
    const kind = (c as { kind: unknown }).kind;
    const refId = typeof c.ref_id === "string" ? c.ref_id : null;
    if (kind === "page")
      return { citeId: c.cite_id, kind: "page", title: c.title, refId, score: null };
    if (kind === "chunk" || kind === "claim_row")
      return {
        citeId: c.cite_id,
        kind: kind === "chunk" ? "passage" : "claim",
        title: c.title,
        ...(c.display_title ? { displayTitle: c.display_title } : {}),
        refId,
        score: refId ? (scoreByChunk.get(refId) ?? null) : null,
      };
    return { citeId: c.cite_id, kind: "other", title: String(c.title ?? kind), refId, score: null };
  });
}

// ------------------------------------------------------------------ composer and checks

export interface Tier3Summary {
  triggered: boolean;
  mode: string | null;
  batches: number;
  failedBatches: number;
  remainderPassages: number;
  remainderDocuments: number;
  mappedPassages: number;
  digests: number;
  shippedDigests: number;
  notesKept: number;
  notesDropped: number;
  wallMs: number | null;
}

function arr(v: unknown): unknown[] {
  return Array.isArray(v) ? v : [];
}

export function tier3Summary(pc: AnswerPostCheck | null | undefined): Tier3Summary | null {
  const t = pc?.tier3 as Record<string, unknown> | undefined;
  if (!t || typeof t !== "object") return null;
  const per = arr(t.per_batch) as Record<string, unknown>[];
  const sum = (k: string) => per.reduce((acc, b) => acc + (num(b[k]) ?? 0), 0);
  return {
    triggered: t.triggered === true,
    mode: typeof t.mode === "string" ? t.mode : null,
    batches: num(t.batches) ?? per.length,
    failedBatches: num(t.failed_batches) ?? 0,
    remainderPassages: num(t.remainder_passages) ?? 0,
    remainderDocuments: num(t.remainder_documents) ?? 0,
    mappedPassages: sum("passages"),
    digests: sum("digests"),
    shippedDigests: arr(t.shipped_digests).length,
    notesKept: sum("notes_kept"),
    notesDropped: sum("notes_dropped"),
    wallMs: num(t.wall_ms),
  };
}

export interface CoverageBucket {
  key: "used" | "summarised" | "checked_not_kept" | "not_read";
  label: string;
  count: number;
}

/** Coverage buckets in document counts (cov-v1 / cov-v2; checked_not_kept since B5). */
export function coverageBuckets(cov: CoverageRecord | null | undefined): CoverageBucket[] | null {
  if (!cov) return null;
  return [
    { key: "used", label: "Used", count: arr(cov.used).length },
    { key: "summarised", label: "Summarised", count: arr(cov.summarised).length },
    {
      key: "checked_not_kept",
      label: "Checked, not kept",
      count: arr(cov.checked_not_kept).length,
    },
    { key: "not_read", label: "Not read", count: arr(cov.not_read).length },
  ];
}

export interface ContextTrim {
  keptPages: number;
  keptChunks: number;
  droppedPages: number;
  droppedChunks: number;
  estTokens: number | null;
  budgetTokens: number | null;
}

export function contextTrim(pc: AnswerPostCheck | null | undefined): ContextTrim | null {
  const t = pc?.context_trim as Record<string, unknown> | undefined;
  if (!t || typeof t !== "object") return null;
  return {
    keptPages: num(t.kept_pages) ?? 0,
    keptChunks: num(t.kept_chunks) ?? 0,
    droppedPages: num(t.dropped_pages) ?? 0,
    droppedChunks: num(t.dropped_chunks) ?? 0,
    estTokens: num(t.est_tokens),
    budgetTokens: num(t.budget_tokens),
  };
}

/** "0.500" style score; "—" for null. */
export function fmtScore(n: number | null | undefined, digits = 3): string {
  return typeof n === "number" && Number.isFinite(n) ? n.toFixed(digits) : "—";
}

/** Milliseconds as "87 ms" / "2.35 s". */
export function fmtMs(ms: number | null | undefined): string {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return "—";
  if (ms >= 1000) return `${(ms / 1000).toFixed(ms >= 10000 ? 1 : 2)} s`;
  return `${ms >= 10 ? Math.round(ms) : ms.toFixed(1)} ms`;
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}
