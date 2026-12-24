// The retrieval story (plan PLAN-UI-r1 §4): the trace as the pipeline it is — router, candidate
// arms, fusion, rerank (score distribution against the floor), delivered context, composer and
// checks — each step with the trace's own numbers. Session 138 lane L-I.
import type { ReactNode } from "react";

import type { TraceAnswer, TraceRow } from "../../api/types";
import { DocName } from "../DocName";
import { Badge, Icon } from "../ui";
import { ScoreChart } from "./ScoreChart";
import {
  type DeliveredItem,
  type TraceModel,
  contextTrim,
  coverageBuckets,
  deliveredFromCitations,
  fmtMs,
  fmtScore,
  plural,
  tier3Summary,
} from "./traceModel";
import styles from "./RetrievalStory.module.css";

export interface RetrievalStoryProps {
  trace: TraceRow;
  model: TraceModel;
}

const ARM_LABELS: Record<string, string> = {
  dense_text: "Semantic · text",
  dense_visual: "Semantic · visual",
  fts: "Keyword",
  kg: "Knowledge graph",
};

function armLabel(name: string): string {
  return ARM_LABELS[name] ?? name;
}

function rec(v: unknown): Record<string, unknown> {
  return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

function str(v: unknown): string | null {
  return typeof v === "string" && v.length > 0 ? v : null;
}

function n(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function Step({
  index,
  title,
  meta,
  summary,
  children,
}: {
  index: number;
  title: string;
  meta?: ReactNode;
  summary?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <li className={styles.step}>
      <span className={styles.marker} aria-hidden="true">
        {index}
      </span>
      <div className={styles.stepBody}>
        <div className={styles.stepHead}>
          <h3 className={styles.stepTitle}>{title}</h3>
          {summary && <span className={styles.stepSummary}>{summary}</span>}
          {meta && <span className={styles.stepMeta}>{meta}</span>}
        </div>
        {children}
      </div>
    </li>
  );
}

function Check({ ok, label }: { ok: boolean | undefined; label: string }) {
  if (ok === undefined) return null;
  return (
    <span className={ok ? styles.checkOk : styles.checkBad}>
      <Icon name={ok ? "check" : "warning"} size={14} />
      {label}
    </span>
  );
}

function Funnel({ model }: { model: TraceModel }) {
  const rows: { label: string; value: number; tone: "base" | "kept" }[] = [
    { label: "Candidates from the arms", value: model.armUnion, tone: "base" },
    { label: "Scored by the reranker", value: model.rerankCount, tone: "base" },
    { label: "At or above the floor", value: model.aboveFloor, tone: "base" },
    { label: "Passages kept for the answer", value: model.delivered, tone: "kept" },
  ];
  const max = Math.max(1, ...rows.map((r) => r.value));
  return (
    <div className={styles.funnel} role="list" aria-label="Retrieval funnel">
      {rows.map((r) => (
        <div key={r.label} className={styles.funnelRow} role="listitem">
          <span className={styles.funnelLabel}>{r.label}</span>
          <span className={styles.funnelTrack}>
            <span
              className={r.tone === "kept" ? styles.funnelBarKept : styles.funnelBar}
              style={{ width: `${r.value === 0 ? 0 : Math.max(1.5, (100 * r.value) / max)}%` }}
            />
          </span>
          <span className={styles.funnelValue}>{r.value}</span>
        </div>
      ))}
      {(model.pages.length > 0 || model.tensions > 0) && (
        <p className={styles.funnelNote}>
          {model.pages.length > 0 && `+ ${plural(model.pages.length, "knowledge page")}`}
          {model.pages.length > 0 && model.tensions > 0 && " · "}
          {model.tensions > 0 && `+ ${plural(model.tensions, "tension")}`} selected alongside the
          passages
        </p>
      )}
    </div>
  );
}

function Legend({ model }: { model: TraceModel }) {
  return (
    <ul className={styles.legend}>
      <li>
        <span className={`${styles.swatch} ${styles.swDelivered}`} />
        Kept <b>{model.delivered}</b>
      </li>
      <li>
        <span className={`${styles.swatch} ${styles.swAbove}`} />
        Above the floor, cut by keep_top <b>{model.aboveNotDelivered}</b>
      </li>
      <li>
        <span className={`${styles.swatch} ${styles.swBelow}`} />
        Below the floor <b>{model.belowFloor}</b>
      </li>
    </ul>
  );
}

function DeliveredList({
  items,
  retrievalOrder,
}: {
  items: DeliveredItem[];
  /** True when listed from the trace: pages carry no number, passages their retrieval #n. */
  retrievalOrder: boolean;
}) {
  if (items.length === 0) return null;
  return (
    <ol className={styles.delivered} aria-label="Delivered context">
      {items.map((it) => (
        <li key={`${it.citeId}-${it.refId ?? ""}`} className={styles.deliveredItem}>
          <span className={styles.citeNo}>
            {!retrievalOrder ? `[${it.citeId}]` : it.kind === "page" ? "–" : `#${it.citeId}`}
          </span>
          <span className={styles.kindTag} data-kind={it.kind}>
            {it.kind === "passage" ? "passage" : it.kind === "page" ? "page" : it.kind}
          </span>
          <span className={styles.deliveredTitle} title={it.displayTitle ? undefined : it.title}>
            <DocName name={it.title} title={it.displayTitle} />
          </span>
          {it.score !== null && <span className={styles.deliveredScore}>{fmtScore(it.score)}</span>}
        </li>
      ))}
    </ol>
  );
}

function deliveredFromTrace(model: TraceModel): DeliveredItem[] {
  return [
    ...model.pages.map((p, i) => ({
      citeId: i + 1,
      kind: "page" as const,
      title: p.title,
      refId: p.pageId,
      score: null,
    })),
    ...model.selectedChunks.map((c) => ({
      citeId: c.citeId,
      kind: "passage" as const,
      title: `passage ${c.chunkId.slice(0, 8)}`,
      refId: c.chunkId,
      score: c.score,
    })),
  ];
}

function ComposerStep({
  index,
  trace,
  answer,
}: {
  index: number;
  trace: TraceRow;
  answer: TraceAnswer | null | undefined;
}) {
  const timings = rec((trace.stages as unknown as Record<string, unknown>).answer_timings);
  const pc = answer?.post_check ?? null;
  const t3 = tier3Summary(pc);
  const buckets = coverageBuckets(answer?.coverage ?? pc?.coverage);
  const cov = answer?.coverage ?? pc?.coverage ?? null;
  const total = buckets ? buckets.reduce((a, b) => a + b.count, 0) : 0;
  const completion = n(timings.completion_ms);
  if (!answer) {
    return (
      <Step index={index} title="Composer and checks">
        <p className={styles.muted}>
          {answer === null
            ? "No answer row is stored for this trace, so there is nothing to show for the composer."
            : "This server does not return the answer with the trace."}
        </p>
      </Step>
    );
  }
  return (
    <Step
      index={index}
      title="Composer and checks"
      summary={
        <>
          {plural(n(pc?.attempts) ?? 1, "attempt")} · status {answer.status}
        </>
      }
      meta={completion !== null ? fmtMs(completion) : undefined}
    >
      <div className={styles.checks}>
        <Check ok={pc?.citation_ok} label="Citation check" />
        <Check ok={pc?.tension_ok} label="Tension check" />
        {pc?.zero_assertion !== undefined && (
          <Check ok={!pc.zero_assertion} label="Makes assertions" />
        )}
        {pc?.page_only === true && <Badge tone="warn">Pages only</Badge>}
        {pc?.empty_selection === true && <Badge tone="warn">Empty selection</Badge>}
      </div>
      <dl className={styles.kv}>
        {n(timings.first_token_ms) !== null && (
          <>
            <dt>First token</dt>
            <dd>{fmtMs(n(timings.first_token_ms))}</dd>
          </>
        )}
        <dt>Composer</dt>
        <dd className={styles.mono}>{answer.composer_version}</dd>
        <dt>Answer language</dt>
        <dd>
          {answer.answer_language}
          {answer.answer_language_requested && answer.answer_language_requested !== "auto"
            ? ` (requested ${answer.answer_language_requested})`
            : " (auto)"}
        </dd>
        {(pc?.unresolved_refs?.length ?? 0) > 0 && (
          <>
            <dt>Unresolved refs</dt>
            <dd>{pc?.unresolved_refs?.map((r) => `[${r}]`).join(" ")}</dd>
          </>
        )}
      </dl>
      {buckets && cov && (
        <div className={styles.coverage}>
          <p className={styles.subhead}>
            Coverage{" "}
            <span className={styles.muted}>
              {`of ${plural(n(cov.pool_documents) ?? total, "document")} in the pool (${plural(
                n(cov.pool_passages) ?? 0,
                "passage",
              )}) · ${cov.definitions}`}
            </span>
          </p>
          {total > 0 && (
            <div className={styles.covBar} aria-hidden="true">
              {buckets.map((b) =>
                b.count > 0 ? (
                  <span
                    key={b.key}
                    className={styles[`cov_${b.key}`]}
                    style={{ flexGrow: b.count }}
                  />
                ) : null,
              )}
            </div>
          )}
          <ul className={styles.covLegend}>
            {buckets.map((b) => (
              <li key={b.key}>
                <span className={`${styles.swatch} ${styles[`cov_${b.key}`]}`} />
                {b.label} <b>{b.count}</b>
              </li>
            ))}
          </ul>
          {n(cov.pages_shipped) !== null && (
            <p className={styles.muted}>
              {`Grounded in ${plural(n(cov.pages_shipped) ?? 0, "knowledge page")}; best passage ${fmtScore(cov.best_score)} against the floor ${fmtScore(cov.tau, 2)}.`}
            </p>
          )}
        </div>
      )}
      {t3 && (
        <div className={styles.tier3}>
          <p className={styles.subhead}>
            Tier 3 summary pass{" "}
            <span className={styles.muted}>
              {t3.triggered ? (t3.mode ?? "triggered") : "not triggered"}
            </span>
          </p>
          {t3.triggered && (
            <dl className={styles.kv}>
              <dt>Remainder</dt>
              <dd>
                {plural(t3.remainderPassages, "passage")} from{" "}
                {plural(t3.remainderDocuments, "document")}
              </dd>
              <dt>Batches</dt>
              <dd>
                {t3.batches}
                {t3.failedBatches > 0 ? ` (${t3.failedBatches} failed)` : ""}
                {t3.wallMs !== null ? ` · ${fmtMs(t3.wallMs)}` : ""}
              </dd>
              <dt>Mapped</dt>
              <dd>
                {plural(t3.mappedPassages, "passage")} → {plural(t3.digests, "digest")} (
                {t3.shippedDigests} shipped)
              </dd>
              <dt>Notes</dt>
              <dd>
                {t3.notesKept} kept · {t3.notesDropped} dropped
              </dd>
            </dl>
          )}
        </div>
      )}
    </Step>
  );
}

export function RetrievalStory({ trace, model }: RetrievalStoryProps) {
  const router = trace.router as unknown as Record<string, unknown>;
  const signals = rec(router.signals);
  const stages = trace.stages as unknown as Record<string, unknown>;
  const timings = rec(stages.timings_ms);
  const kw = rec(stages.keyword_llm);
  const fusionParams = rec(stages.fusion_params);
  const rerankModel = rec(stages.rerank_model);
  const answer = trace.answer;
  const matchedBy = Array.isArray(signals.matched_by) ? (signals.matched_by as string[]) : [];
  const probeHits = rec(signals.probe_hits);
  const normalized = str(router.normalized_query) ?? "";
  const question = trace.query ?? "";
  const kwTerms = Array.isArray(kw.terms) ? kw.terms.length : null;
  const kwTargets = Array.isArray(kw.targets) ? (kw.targets as string[]) : [];
  const quotas = rec(fusionParams.pool_quotas);
  const weights = rec(fusionParams.weights);
  const nonUnitWeights = Object.entries(weights).filter(([, w]) => w !== 1);
  const rerankQuery = trace.stages.rerank_query;
  const ctx = contextTrim(answer?.post_check);
  const t3 = tier3Summary(answer?.post_check);

  const deliveredItems =
    answer?.citations && answer.citations.length > 0
      ? deliveredFromCitations(answer.citations, model.scoreByChunk)
      : deliveredFromTrace(model);
  const fromCitations = !!(answer?.citations && answer.citations.length > 0);
  const passages = deliveredItems.filter((d) => d.kind === "passage" || d.kind === "claim").length;
  const pages = deliveredItems.filter((d) => d.kind === "page").length;
  const nothingCleared = model.rerankCount > 0 && model.aboveFloor === 0;

  return (
    <section className={styles.story} aria-labelledby="retrieval-story-heading">
      <div className={styles.storyHead}>
        <h2 id="retrieval-story-heading" className={styles.h2}>
          Retrieval
        </h2>
        <span className={styles.muted}>From the router to the composer, in order.</span>
      </div>

      <Funnel model={model} />

      {nothingCleared && (
        <div className={styles.alert} role="note">
          <Icon name="warning" size={16} />
          <p>
            <b>No passage cleared the relevance floor.</b>{" "}
            {`Best score ${fmtScore(model.bestScore)} against τ ${fmtScore(model.tau, 2)}, so no document passage reached the composer`}
            {model.pages.length > 0
              ? `; the answer was written from ${plural(model.pages.length, "knowledge page")} only.`
              : "."}
          </p>
        </div>
      )}

      <ol className={styles.steps}>
        <Step
          index={1}
          title="Router"
          summary={
            <>
              <Badge tone="accent">{trace.router.path}</Badge>
              {str(signals.path) && <span>{str(signals.path)}</span>}
            </>
          }
        >
          <dl className={styles.kv}>
            {matchedBy.length > 0 && (
              <>
                <dt>Matched by</dt>
                <dd className={styles.chips}>
                  {matchedBy.map((m) => (
                    <code key={m} className={styles.chip}>
                      {m}
                    </code>
                  ))}
                </dd>
              </>
            )}
            {Object.keys(probeHits).length > 0 && (
              <>
                <dt>Probe hits</dt>
                <dd>
                  {Object.entries(probeHits)
                    .map(([k, v]) => `${String(v)} ${k}`)
                    .join(" · ")}
                </dd>
              </>
            )}
            <dt>Query language</dt>
            <dd>{trace.router.query_language}</dd>
            <dt>Normalized query</dt>
            <dd>
              {normalized === question.trim() || normalized === question ? (
                <span className={styles.muted}>same as the question</span>
              ) : (
                normalized
              )}
            </dd>
          </dl>
        </Step>

        <Step
          index={2}
          title="Candidate arms"
          summary={`${plural(model.armUnion, "distinct passage")}`}
          meta={n(timings.embed) !== null ? `embed ${fmtMs(n(timings.embed))}` : undefined}
        >
          <div className={styles.arms}>
            {model.arms.map((a) => (
              <div key={a.name} className={styles.arm}>
                <span className={styles.armName}>{armLabel(a.name)}</span>
                <span className={styles.armCount}>{a.count}</span>
                <span className={styles.armMs}>{fmtMs(a.ms)}</span>
              </div>
            ))}
          </div>
          {kwTerms !== null && (
            <p className={styles.line}>
              {`Keyword expansion: ${plural(kwTerms, "term")}`}
              {kwTargets.length > 0 ? ` incl. ${kwTargets.join(", ")}` : ""}
              {n(kw.llm_ms) !== null ? ` · ${fmtMs(n(kw.llm_ms))}` : ""}
              {n(kw.candidates) !== null ? ` · ${n(kw.candidates)} candidates matched` : ""}
              {str(kw.fallback) ? ` · fallback ${str(kw.fallback)}` : ""}
            </p>
          )}
        </Step>

        <Step
          index={3}
          title="Fusion"
          summary={`${plural(model.fusedCount, "fused passage")}`}
          meta={n(timings.fuse) !== null ? fmtMs(n(timings.fuse)) : undefined}
        >
          <p className={styles.line}>
            Reciprocal rank fusion
            {n(fusionParams.rrf_k) !== null ? ` (k ${n(fusionParams.rrf_k)})` : ""}
            {str(fusionParams.pool_mode) ? ` · pool ${str(fusionParams.pool_mode)}` : ""}
            {Object.keys(quotas).length > 0
              ? `: ${Object.entries(quotas)
                  .map(([k, v]) => `${armLabel(k)} ${String(v)}`)
                  .join(", ")}`
              : ""}
            {nonUnitWeights.length > 0
              ? ` · weights ${nonUnitWeights.map(([k, v]) => `${k} ${String(v)}`).join(", ")}`
              : ""}
          </p>
        </Step>

        <Step
          index={4}
          title="Rerank"
          summary={`${model.aboveFloor} of ${model.rerankCount} at or above τ ${fmtScore(model.tau, 2)} · keep_top ${model.keepTop} · kept ${model.kept}`}
          meta={n(timings.rerank) !== null ? fmtMs(n(timings.rerank)) : undefined}
        >
          <ScoreChart points={model.points} tau={model.tau} keepTop={model.keepTop} />
          <Legend model={model} />
          <p className={styles.line}>
            {str(rerankModel.profile) ?? "reranker"}
            {str(rerankModel.query_mode) ? ` · query ${str(rerankModel.query_mode)}` : ""}
            {` · best ${fmtScore(model.bestScore)}`}
            {rerankQuery && rerankQuery !== trace.router.normalized_query
              ? ` · scored against “${rerankQuery}”${
                  trace.stages.rerank_query_language
                    ? ` (${trace.stages.rerank_query_language})`
                    : ""
                }`
              : ""}
          </p>
        </Step>

        <Step
          index={5}
          title="Delivered context"
          summary={`${plural(pages, "page")} + ${plural(passages, "passage")}${
            t3 && t3.shippedDigests > 0 ? ` + ${plural(t3.shippedDigests, "digest")}` : ""
          }`}
        >
          {ctx && (
            <p className={styles.line}>
              {`Context budget ${ctx.estTokens?.toLocaleString("en") ?? "—"} of ${
                ctx.budgetTokens?.toLocaleString("en") ?? "—"
              } tokens`}
              {ctx.droppedPages + ctx.droppedChunks > 0
                ? ` · trimmed ${plural(ctx.droppedPages, "page")} and ${plural(ctx.droppedChunks, "passage")}`
                : " · nothing trimmed"}
            </p>
          )}
          {!fromCitations && (
            <p className={styles.muted}>
              {answer?.citations_reason === "not_reconstructible"
                ? "The delivered numbering for this answer was not stored and cannot be rebuilt; listed from the trace in retrieval order (pages first, then passages by retrieval number #n)."
                : "Listed from the trace in retrieval order (pages first, then passages by retrieval number #n)."}
            </p>
          )}
          <DeliveredList items={deliveredItems} retrievalOrder={!fromCitations} />
        </Step>

        <ComposerStep index={6} trace={trace} answer={answer} />
      </ol>
    </section>
  );
}
