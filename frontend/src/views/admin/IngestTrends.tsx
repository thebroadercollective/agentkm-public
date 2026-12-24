// Ingest Trends admin tab (Wave 6a Task B7). Read-only roll-ups over
// GET /admin/ingest/trends (reports.py):
//
//   • docs_processed — a genuine weekly series → stacked-bar TrendChart.
//   • gates          — LATEST gate STATE per (source_type×language×stage×metric),
//                      an upsert table, NOT a time-series → a current-state
//                      pass/fail matrix. Do NOT plot it over time.
//   • queue_depth    — a live snapshot (jobs + review_items histograms) → tables.
//
// Server rows render as-is (Global constraint 8: the backend already bounds the
// result). Proves loading / empty / error / 403 (Global constraint 14).
import { useCallback, useEffect, useState } from "react";

import { ApiError, getIngestTrends } from "../../api/client";
import type {
  DocsProcessedBucket,
  IngestGate,
  IngestTrends as IngestTrendsData,
  QueueJobDepth,
  QueueReviewDepth,
} from "../../api/types";
import { Badge, type BadgeTone } from "../../components/ui/Badge";
import { Card } from "../../components/ui/Card";
import { EmptyState } from "../../components/ui/EmptyState";
import { Spinner } from "../../components/ui/Spinner";
import { Table } from "../../components/ui/Table";
import { TrendChart, type TrendSeries } from "./TrendChart";
import styles from "./IngestTrends.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

// --- gate state: three values, not two (OI-182 margin guard, D-IMPL-240 A3) -----------------
// `passing` is what the MEASUREMENT said; `marginal` says it cleared its bar by less than the
// pre-registered 0.01, which is inside the noise, so km.claims.strata degrades the cell and its
// claims stay advisory. The three words are the ones `km strata show` prints
// (km.claims.strata_margin.gate_status) — one vocabulary across the surfaces.
type GateState = "lit" | "lit-marginal" | "fail";

function gateState(g: IngestGate): GateState {
  if (!g.passing) return "fail";
  return g.marginal ? "lit-marginal" : "lit";
}

function gateTone(g: IngestGate): BadgeTone {
  const state = gateState(g);
  if (state === "fail") return "error";
  return state === "lit-marginal" ? "warn" : "ok";
}

const GATE_TITLE: Record<GateState, string> = {
  lit: "Passed clear of its bar. Not a quality claim: 0.01 is a pre-registered convention, not a measured noise floor.",
  "lit-marginal":
    "Passed, but within 0.01 of its bar — indistinguishable from a failure at this pack size, so the cell's claims stay advisory (OI-182).",
  fail: "Measured below its bar — the cell's claims are advisory.",
};

const TRUST_TITLE =
  "What instrument produced this row, weakest-first: seed-unevidenced < T1-transferred (synthetic gold transferred to a real corpus — known-weak) < fable-silver-real (machine, never human truth) < human-gold.";

// Theme-aware token palette (defined in IngestTrends.module.css). source_type
// is an 11-value enum × 2 languages, so a window can hold up to 22 strata — far
// more than a fixed hand-picked palette. Tokens cover the common case; anything
// beyond falls back to a deterministic golden-angle hue (see seriesColor) so
// fills never collide. NFR-1: pure CSS, no external color asset.
const SERIES_COLORS = [
  "var(--series-1)",
  "var(--series-2)",
  "var(--series-3)",
  "var(--series-4)",
  "var(--series-5)",
  "var(--series-6)",
  "var(--series-7)",
  "var(--series-8)",
  "var(--series-9)",
  "var(--series-10)",
];

/** A distinct fill per stratum index: the theme-aware token palette first, then
 *  deterministic golden-angle hues past it. Golden-angle (137.508°) spacing
 *  keeps successive hues far apart, so distinct indices never map to the same
 *  color even at the full source_type×language cardinality — replacing the old
 *  `i % len` cycle that collided strata to identical fills. */
export function seriesColor(index: number): string {
  if (index < SERIES_COLORS.length) return SERIES_COLORS[index];
  const hue = ((index - SERIES_COLORS.length) * 137.508) % 360;
  return `hsl(${hue.toFixed(1)} 55% 45%)`;
}

interface TrendModel {
  weeks: string[];
  series: TrendSeries[];
  values: number[][];
}

/** Pivot the flat weekly buckets into a (week × stratum) matrix for TrendChart. */
export function buildTrendModel(buckets: DocsProcessedBucket[]): TrendModel {
  const weeks = [...new Set(buckets.map((b) => b.week))].sort();
  const stratumKeys = [...new Set(buckets.map((b) => `${b.source_type} · ${b.language}`))].sort();
  const series: TrendSeries[] = stratumKeys.map((label, i) => ({
    key: label,
    label,
    color: seriesColor(i),
  }));
  const weekIx = new Map(weeks.map((w, i) => [w, i]));
  const stratIx = new Map(stratumKeys.map((s, i) => [s, i]));
  const values: number[][] = weeks.map(() => stratumKeys.map(() => 0));
  for (const b of buckets) {
    const wi = weekIx.get(b.week);
    const si = stratIx.get(`${b.source_type} · ${b.language}`);
    if (wi !== undefined && si !== undefined) values[wi][si] += b.count;
  }
  return { weeks, series, values };
}

function num(v: number | null): string {
  return v === null ? "—" : Number.isInteger(v) ? String(v) : Number(v.toFixed(3)).toString();
}

/** ISO window-start → YYYY-MM-DD, tolerant of a malformed timestamp. */
function windowStartLabel(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toISOString().slice(0, 10);
}

export function IngestTrends() {
  const [data, setData] = useState<IngestTrendsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setForbidden(false);
    setError(null);
    try {
      setData(await getIngestTrends());
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Ingest trends failed to load: ${describeError(e)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (forbidden) {
    return (
      <section className={styles.page}>
        <EmptyState
          title="Admin access required"
          description="Ingest trends are visible to administrators only."
          tone="error"
        />
      </section>
    );
  }

  if (loading) {
    return (
      <section className={styles.page}>
        <Spinner label="Loading ingest trends" />
      </section>
    );
  }

  if (error) {
    return (
      <section className={styles.page}>
        <EmptyState
          title="Could not load ingest trends"
          description={error}
          tone="error"
          action={{ label: "Retry", onClick: () => void load() }}
        />
      </section>
    );
  }

  if (!data) return null;

  const trend = buildTrendModel(data.docs_processed);

  return (
    <section className={styles.page}>
      <h2 className={styles.h2}>Ingest trends</h2>

      <Card padding="none">
        <div className={styles.cardHead}>
          <h3 className={styles.h3}>Documents processed</h3>
          <p className={styles.sub}>
            Weekly, by source type and language · since {windowStartLabel(data.window_start)}
          </p>
        </div>
        {data.truncated?.docs_processed && (
          <p className={styles.truncated} role="status">
            Showing {data.docs_processed.length} rows — the documents-processed roll-up was
            truncated at the display cap; older activity may be missing.
          </p>
        )}
        <div className={styles.chartBody}>
          {trend.weeks.length === 0 ? (
            <EmptyState
              title="No documents processed yet"
              description="Nothing has been ingested in the selected window."
            />
          ) : (
            <TrendChart
              weeks={trend.weeks}
              series={trend.series}
              values={trend.values}
              title="Documents processed per week, stacked by source type and language"
            />
          )}
        </div>
      </Card>

      <Card padding="none">
        <div className={styles.cardHead}>
          <h3 className={styles.h3}>Gate pass-rate — current state</h3>
          <p className={styles.sub}>
            Latest measured value per source type × language × stage × metric (not a time series).
          </p>
        </div>
        {data.truncated?.gates && (
          <p className={styles.truncated} role="status">
            Showing {data.gates.length} rows — the gate list was truncated at the display cap; some
            strata may be missing.
          </p>
        )}
        <Table<IngestGate>
          caption="Gate pass-rate current state"
          rowKey={(g) => `${g.source_type}|${g.language}|${g.stage}|${g.metric}`}
          rows={data.gates}
          emptyMessage="No gate measurements recorded yet."
          columns={[
            { key: "source_type", header: "Source", render: (g) => g.source_type },
            { key: "language", header: "Lang", render: (g) => g.language },
            { key: "stage", header: "Stage", render: (g) => g.stage },
            { key: "metric", header: "Metric", render: (g) => g.metric },
            { key: "measured", header: "Measured", align: "right", render: (g) => num(g.measured) },
            {
              key: "threshold",
              header: "Threshold",
              align: "right",
              render: (g) => num(g.threshold),
            },
            {
              key: "passing",
              header: "State",
              // OI-182 (D-IMPL-240 A3): three states, not two. `lit-marginal` is a row that
              // PASSED but cleared its bar by less than 0.01, and the claim plane degrades its
              // cell — showing that as a green "pass" is the exact green-here/degraded-there
              // split the degradations catalog exists to prevent.
              render: (g) => (
                <Badge tone={gateTone(g)} title={GATE_TITLE[gateState(g)]}>
                  {gateState(g)}
                </Badge>
              ),
            },
            {
              key: "trust",
              header: "Trust",
              // OI-192 (D-IMPL-240 A4): WHAT INSTRUMENT lit the cell. Every row on live km is
              // `T1-transferred` — a synthetic reading transferred to a real corpus.
              render: (g) => (
                <Badge tone={g.trust === "T1-transferred" ? "warn" : "neutral"} title={TRUST_TITLE}>
                  {g.trust}
                </Badge>
              ),
            },
          ]}
        />
      </Card>

      <div className={styles.queueRow}>
        <Card padding="none">
          <div className={styles.cardHead}>
            <h3 className={styles.h3}>Job queue depth</h3>
            <p className={styles.sub}>Live snapshot · by stage and status</p>
          </div>
          {data.truncated?.jobs && (
            <p className={styles.truncated} role="status">
              Showing {data.queue_depth.jobs.length} rows — the job queue snapshot was truncated at
              the display cap; more exist.
            </p>
          )}
          <Table<QueueJobDepth>
            caption="Job queue depth"
            rowKey={(r) => `${r.stage}|${r.status}`}
            rows={data.queue_depth.jobs}
            emptyMessage="No jobs in flight."
            columns={[
              { key: "stage", header: "Stage", render: (r) => r.stage },
              { key: "status", header: "Status", render: (r) => <Badge>{r.status}</Badge> },
              { key: "count", header: "Count", align: "right", render: (r) => r.count },
            ]}
          />
        </Card>

        <Card padding="none">
          <div className={styles.cardHead}>
            <h3 className={styles.h3}>Review queue depth</h3>
            <p className={styles.sub}>Live snapshot · by kind and status</p>
          </div>
          {data.truncated?.review_items && (
            <p className={styles.truncated} role="status">
              Showing {data.queue_depth.review_items.length} rows — the review queue snapshot was
              truncated at the display cap; more exist.
            </p>
          )}
          <Table<QueueReviewDepth>
            caption="Review queue depth"
            rowKey={(r) => `${r.kind}|${r.status}`}
            rows={data.queue_depth.review_items}
            emptyMessage="No open review items."
            columns={[
              { key: "kind", header: "Kind", render: (r) => r.kind },
              { key: "status", header: "Status", render: (r) => <Badge>{r.status}</Badge> },
              { key: "count", header: "Count", align: "right", render: (r) => r.count },
            ]}
          />
        </Card>
      </div>
    </section>
  );
}
