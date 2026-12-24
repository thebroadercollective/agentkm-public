// Eval admin tab (Wave 6a Task B7). Read-only over the km-eval reports:
//
//   • GET /admin/eval/runs        — the run index (newest-first).
//   • GET /admin/eval/runs/{id}   — one scored EvalReport, rendered verbatim:
//       each suite's gold-version content hash (M28), scores, and gates with
//       pass/fail styling (+ a measured-vs-threshold GateBars chart).
//
// Index fields can be null on a malformed report (see EvalRunSummary); suites
// iterate `suite` (NOT `.name`). Proves loading / empty / error / 403
// (Global constraint 14).
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, getEvalRun, listEvalRuns } from "../../api/client";
import type { EvalRunSummary, EvalReport, EvalSuiteResult } from "../../api/types";
import { Badge } from "../../components/ui/Badge";
import { Card } from "../../components/ui/Card";
import { EmptyState } from "../../components/ui/EmptyState";
import { Spinner } from "../../components/ui/Spinner";
import { StatusLine } from "../../components/ui/StatusLine";
import { Table } from "../../components/ui/Table";
import { GateBars, type GateBar } from "./GateBars";
import styles from "./Eval.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Newest-first; a null `created_at` sorts last (undated/malformed report). */
function byNewest(a: EvalRunSummary, b: EvalRunSummary): number {
  if (a.created_at === b.created_at) return a.run_id < b.run_id ? 1 : -1;
  if (a.created_at === null) return 1;
  if (b.created_at === null) return -1;
  return a.created_at < b.created_at ? 1 : -1;
}

/** Stringify a verbatim score value for display without assuming a shape. */
function scoreText(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number")
    return Number.isInteger(v) ? String(v) : Number(v.toFixed(4)).toString();
  if (typeof v === "string" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
}

function gateLabel(g: EvalSuiteResult["gates"][number]): string {
  if (!g.stratum) return g.gate;
  const strat = Object.values(g.stratum).join("·");
  return strat ? `${g.gate} (${strat})` : g.gate;
}

function SuiteBlock({ suite }: { suite: EvalSuiteResult }) {
  const hash = suite.gold_manifest?.content_hash ?? "—";
  const scoreEntries = Object.entries(suite.scores ?? {});
  const bars: GateBar[] = (suite.gates ?? []).map((g) => ({
    label: gateLabel(g),
    measured: g.measured,
    threshold: g.threshold,
    passing: g.passing,
  }));

  return (
    <Card padding="none" className={styles.suite}>
      <div className={styles.suiteHead}>
        <h4 className={styles.suiteName}>{suite.suite}</h4>
        <span className={styles.goldHash} title="Gold-set content hash (M28)">
          gold {hash === "—" ? hash : hash.slice(0, 12)}
        </span>
      </div>

      {scoreEntries.length > 0 && (
        <dl className={styles.scores}>
          {scoreEntries.map(([k, v]) => (
            <div key={k} className={styles.scoreItem}>
              <dt className={styles.scoreKey}>{k}</dt>
              <dd className={styles.scoreVal}>{scoreText(v)}</dd>
            </div>
          ))}
        </dl>
      )}

      {bars.length > 0 ? (
        <>
          <div className={styles.chartBody}>
            <GateBars gates={bars} title={`${suite.suite} — measured vs threshold per gate`} />
          </div>
          <Table
            caption={`${suite.suite} gates`}
            rowKey={(g) =>
              `${g.gate}|${g.metric}|${g.stratum ? Object.values(g.stratum).join("·") : ""}`
            }
            rows={suite.gates}
            columns={[
              { key: "gate", header: "Gate", render: (g) => gateLabel(g) },
              { key: "metric", header: "Metric", render: (g) => g.metric },
              {
                key: "measured",
                header: "Measured",
                align: "right",
                render: (g) => scoreText(g.measured),
              },
              {
                key: "threshold",
                header: "Threshold",
                align: "right",
                render: (g) => scoreText(g.threshold),
              },
              {
                key: "passing",
                header: "State",
                render: (g) => (
                  <Badge tone={g.passing ? "ok" : "error"}>{g.passing ? "pass" : "fail"}</Badge>
                ),
              },
            ]}
          />
        </>
      ) : (
        <p className={styles.noGates}>No gates evaluated for this suite.</p>
      )}
    </Card>
  );
}

export function Eval() {
  const [runs, setRuns] = useState<EvalRunSummary[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [selected, setSelected] = useState<string | null>(null);
  const [report, setReport] = useState<EvalReport | null>(null);
  const [reportLoading, setReportLoading] = useState(false);
  const [reportError, setReportError] = useState<string | null>(null);

  const loadRuns = useCallback(async () => {
    setLoading(true);
    setForbidden(false);
    setError(null);
    try {
      setRuns(await listEvalRuns());
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Eval runs failed to load: ${describeError(e)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRuns();
  }, [loadRuns]);

  // Guards the async continuation against a stale response: a fast open-A →
  // open-B where A resolves after B must not leave the admin viewing A's report
  // while the list highlights B. We capture the requested id and bail if the
  // selection moved on before the fetch settled.
  const reqRunRef = useRef<string | null>(null);

  const openRun = useCallback(async (runId: string) => {
    reqRunRef.current = runId;
    setSelected(runId);
    setReport(null);
    setReportError(null);
    setReportLoading(true);
    try {
      const report = await getEvalRun(runId);
      if (reqRunRef.current !== runId) return;
      setReport(report);
    } catch (e) {
      if (reqRunRef.current !== runId) return;
      setReportError(`Could not open run: ${describeError(e)}`);
    } finally {
      if (reqRunRef.current === runId) setReportLoading(false);
    }
  }, []);

  if (forbidden) {
    return (
      <section className={styles.page}>
        <EmptyState
          title="Admin access required"
          description="Evaluation reports are visible to administrators only."
          tone="error"
        />
      </section>
    );
  }

  if (loading) {
    return (
      <section className={styles.page}>
        <Spinner label="Loading eval runs" />
      </section>
    );
  }

  if (error) {
    return (
      <section className={styles.page}>
        <EmptyState
          title="Could not load eval runs"
          description={error}
          tone="error"
          action={{ label: "Retry", onClick: () => void loadRuns() }}
        />
      </section>
    );
  }

  const sorted = runs ? [...runs].sort(byNewest) : [];

  return (
    <section className={styles.page}>
      <h2 className={styles.h2}>Evaluation runs</h2>

      {sorted.length === 0 ? (
        <EmptyState
          title="No eval runs yet"
          description="Run km-eval to produce a scored report."
        />
      ) : (
        <div className={styles.layout}>
          <Card padding="none" className={styles.runList}>
            <Table<EvalRunSummary>
              caption="Eval runs, newest first"
              rowKey={(r) => r.run_id}
              rows={sorted}
              onRowClick={(r) => void openRun(r.run_id)}
              columns={[
                {
                  key: "run_id",
                  header: "Run",
                  render: (r) => (
                    <span className={r.run_id === selected ? styles.runActive : undefined}>
                      {r.run_id}
                    </span>
                  ),
                },
                { key: "created_at", header: "Created", render: (r) => r.created_at ?? "—" },
                { key: "suites", header: "Suites", align: "right", render: (r) => r.suites.length },
              ]}
            />
          </Card>

          <div className={styles.detail}>
            {!selected && (
              <EmptyState
                title="Select a run"
                description="Choose a run to see its suite scores and gates."
              />
            )}
            {selected && reportLoading && <Spinner label="Loading report" />}
            {selected && reportError && <StatusLine tone="error">{reportError}</StatusLine>}
            {selected && report && (
              <>
                <div className={styles.reportMeta}>
                  <span className={styles.metaKey}>harness</span> {report.harness_version || "—"}
                  <span className={styles.metaKey}>config</span>
                  <code className={styles.mono}>{report.config_hash || "—"}</code>
                </div>
                {report.suites.length === 0 ? (
                  <StatusLine tone="warn">This report has no suites.</StatusLine>
                ) : (
                  report.suites.map((s) => <SuiteBlock key={s.suite} suite={s} />)
                )}
              </>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
