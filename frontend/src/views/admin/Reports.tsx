// Reports admin tab (Wave 6a Task B8; FR-A3 weekly report + FR-E3 burn-in
// promotion, addendum #7 / D-IMPL-57). Two panels:
//  (a) Weekly — list reports, render one (the four FR-A3 items), generate now.
//  (b) Burn-in — precision/sample/window vs the ≥70% gate, the candidate list,
//      and a Promote action enabled ONLY when the backend reports `promotable`.
// The precision meter makes the gate legible; promotion is an audited, reversible
// admin action (each promoted tension can be demoted individually).
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  generateWeeklyReport,
  getBurninStatus,
  getWeeklyReport,
  listWeeklyReports,
  promoteBurnin,
} from "../../api/client";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  Modal,
  Spinner,
  StatusLine,
  Table,
} from "../../components/ui";
import type {
  BurninMeasurement,
  BurninStatus,
  WeeklyReportBody,
  WeeklyReportPayload,
  WeeklyReportSummary,
} from "../../api/types";
import styles from "./Reports.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** Render a fraction as a percent, or "n/a" when the sample is empty (null). */
function pct(value: number | null): string {
  return value === null ? "n/a" : `${(value * 100).toFixed(1)}%`;
}

// ---------------------------------------------------------------------------
// Precision meter — the signature element. A 0–100% bar with a marker at the
// threshold; fill reads ok (met) vs warn (below). An empty sample renders as a
// distinct "n/a" track rather than a misleading 0%.
// ---------------------------------------------------------------------------
function PrecisionMeter({ precision, threshold }: { precision: number | null; threshold: number }) {
  const met = precision !== null && precision >= threshold;
  const fillPct = precision === null ? 0 : Math.min(100, Math.max(0, precision * 100));
  const markerPct = Math.min(100, Math.max(0, threshold * 100));
  return (
    <div className={styles.meter}>
      <div className={styles.meterHead}>
        <span className={styles.meterValue} data-empty={precision === null}>
          {pct(precision)}
        </span>
        <Badge tone={precision === null ? "neutral" : met ? "ok" : "warn"}>
          {precision === null ? "no sample" : met ? "gate met" : "below gate"}
        </Badge>
      </div>
      <div
        className={styles.track}
        role="meter"
        aria-valuenow={precision === null ? undefined : Math.round(fillPct)}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label={`Burn-in precision vs ${pct(threshold)} gate`}
      >
        <div className={met ? styles.fillOk : styles.fillWarn} style={{ width: `${fillPct}%` }} />
        <div className={styles.marker} style={{ left: `${markerPct}%` }} />
      </div>
      <div className={styles.meterFoot}>
        <span>0%</span>
        <span className={styles.gateLabel} style={{ left: `${markerPct}%` }}>
          ≥ {pct(threshold)} gate
        </span>
        <span>100%</span>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Weekly report body — the four FR-A3 items.
// ---------------------------------------------------------------------------
function WeeklyBody({ body }: { body: WeeklyReportBody }) {
  const { docs_processed, gate_pass_rates, queue_depths, tension_precision } = body;
  return (
    <div className={styles.reportGrid}>
      <Card>
        <h4 className={styles.cardTitle}>Documents processed</h4>
        <p className={styles.bigStat}>{docs_processed.total}</p>
        <dl className={styles.kv}>
          {Object.entries(docs_processed.by_status).map(([status, n]) => (
            <div key={status} className={styles.kvRow}>
              <dt>{status}</dt>
              <dd>{n}</dd>
            </div>
          ))}
        </dl>
      </Card>

      <Card>
        <h4 className={styles.cardTitle}>Gate pass rate</h4>
        <p className={styles.bigStat}>{pct(gate_pass_rates.pass_rate)}</p>
        <p className={styles.subStat}>
          {gate_pass_rates.passing} / {gate_pass_rates.total} strata passing
        </p>
        {gate_pass_rates.strata.length > 0 && (
          <ul className={styles.strata}>
            {gate_pass_rates.strata.map((s) => (
              <li key={`${s.source_type}-${s.language}-${s.stage}-${s.metric}`}>
                <Badge tone={s.passing ? "ok" : "error"}>{s.passing ? "pass" : "fail"}</Badge>
                <span className={styles.stratumKey}>
                  {s.source_type}·{s.language}·{s.stage}·{s.metric}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <Card>
        <h4 className={styles.cardTitle}>Queue depths</h4>
        <div className={styles.queues}>
          <div>
            <p className={styles.queueLabel}>Jobs</p>
            <dl className={styles.kv}>
              {Object.entries(queue_depths.jobs).map(([k, n]) => (
                <div key={k} className={styles.kvRow}>
                  <dt>{k}</dt>
                  <dd>{n}</dd>
                </div>
              ))}
              {Object.keys(queue_depths.jobs).length === 0 && <p className={styles.none}>None</p>}
            </dl>
          </div>
          <div>
            <p className={styles.queueLabel}>Review items</p>
            <dl className={styles.kv}>
              {Object.entries(queue_depths.review_items).map(([k, n]) => (
                <div key={k} className={styles.kvRow}>
                  <dt>{k}</dt>
                  <dd>{n}</dd>
                </div>
              ))}
              {Object.keys(queue_depths.review_items).length === 0 && (
                <p className={styles.none}>None</p>
              )}
            </dl>
          </div>
        </div>
      </Card>

      <Card>
        <h4 className={styles.cardTitle}>Tension precision (burn-in)</h4>
        <BurninSummary m={tension_precision} />
      </Card>
    </div>
  );
}

function BurninSummary({ m }: { m: BurninMeasurement }) {
  return (
    <>
      <PrecisionMeter precision={m.precision} threshold={m.threshold} />
      <dl className={styles.kv}>
        <div className={styles.kvRow}>
          <dt>Sample size</dt>
          <dd>{m.sample_size}</dd>
        </div>
        <div className={styles.kvRow}>
          <dt>Window</dt>
          <dd>
            {m.window.size} over {m.window.weeks}w / min {m.window.min_adjudications} (by{" "}
            {m.window.basis})
          </dd>
        </div>
        <div className={styles.kvRow}>
          <dt>Promotable</dt>
          <dd>
            <Badge tone={m.promotable ? "ok" : "neutral"}>{m.promotable ? "yes" : "not yet"}</Badge>
          </dd>
        </div>
      </dl>
    </>
  );
}

// ---------------------------------------------------------------------------
// Weekly panel
// ---------------------------------------------------------------------------
function WeeklyPanel() {
  const [list, setList] = useState<WeeklyReportSummary[] | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<WeeklyReportPayload | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const [status, setStatus] = useState<string | null>(null);

  const load = useCallback(async () => {
    setList(null);
    setError(null);
    setForbidden(false);
    try {
      setList(await listWeeklyReports());
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Couldn't load reports: ${describeError(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // Guards the async continuation against a stale response: a fast View-A →
  // View-B where A resolves after B must not overwrite B's detail. We capture
  // the requested id in a ref and bail if the selection moved on.
  const reqReportRef = useRef<string | null>(null);

  const open = useCallback(async (id: string) => {
    reqReportRef.current = id;
    setSelectedId(id);
    setSelected(null);
    setDetailError(null);
    try {
      const report = await getWeeklyReport(id);
      if (reqReportRef.current !== id) return;
      setSelected(report);
    } catch (e) {
      if (reqReportRef.current !== id) return;
      setDetailError(`Couldn't open report: ${describeError(e)}`);
    }
  }, []);

  const generate = useCallback(async () => {
    setGenerating(true);
    setStatus(null);
    try {
      const report = await generateWeeklyReport();
      reqReportRef.current = report.report_id;
      setStatus(`Generated report for ${report.period_start?.slice(0, 10) ?? "the period"}.`);
      setSelected(report);
      setSelectedId(report.report_id);
      setList((prev) => [report, ...(prev ?? []).filter((r) => r.report_id !== report.report_id)]);
    } catch (e) {
      setStatus(`Couldn't generate report: ${describeError(e)}`);
    } finally {
      setGenerating(false);
    }
  }, []);

  const columns = useMemo(
    () => [
      {
        key: "period",
        header: "Period",
        render: (r: WeeklyReportSummary) =>
          `${r.period_start?.slice(0, 10) ?? "—"} → ${r.period_end?.slice(0, 10) ?? "—"}`,
      },
      {
        key: "generated_by",
        header: "By",
        render: (r: WeeklyReportSummary) => r.generated_by ?? "system",
      },
      {
        key: "created_at",
        header: "Created",
        render: (r: WeeklyReportSummary) => r.created_at.slice(0, 16).replace("T", " "),
      },
      {
        key: "action",
        header: "",
        align: "right" as const,
        render: (r: WeeklyReportSummary) => (
          <Button size="sm" variant="secondary" onClick={() => void open(r.report_id)}>
            View
          </Button>
        ),
      },
    ],
    [open],
  );

  if (forbidden) {
    return (
      <EmptyState
        tone="error"
        title="Admin role required"
        description="Weekly reports are restricted to administrators."
      />
    );
  }

  return (
    <div className={styles.panelBody}>
      <div className={styles.panelActions}>
        <Button variant="primary" onClick={() => void generate()} disabled={generating}>
          {generating ? "Generating…" : "Generate now"}
        </Button>
      </div>
      {status && (
        <StatusLine tone={status.startsWith("Couldn't") ? "error" : "ok"}>{status}</StatusLine>
      )}

      {error && (
        <EmptyState
          tone="error"
          title="Couldn't load reports"
          description={error}
          action={{ label: "Retry", onClick: () => void load() }}
        />
      )}
      {!error && list === null && <Spinner label="Loading reports" />}
      {!error && list !== null && list.length === 0 && (
        <EmptyState
          title="No weekly reports yet"
          description="Generate the first one to snapshot throughput, gates, queues, and burn-in precision."
        />
      )}
      {!error && list !== null && list.length > 0 && (
        <Table columns={columns} rows={list} rowKey={(r) => r.report_id} caption="Weekly reports" />
      )}

      {selectedId && (
        <div className={styles.detail}>
          {detailError ? (
            <StatusLine tone="error">{detailError}</StatusLine>
          ) : selected === null ? (
            <Spinner label="Loading report" />
          ) : (
            <>
              <h3 className={styles.detailTitle}>
                Report · {selected.period_start?.slice(0, 10) ?? "—"} →{" "}
                {selected.period_end?.slice(0, 10) ?? "—"}
              </h3>
              <WeeklyBody body={selected.payload} />
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Burn-in panel
// ---------------------------------------------------------------------------
function BurninPanel() {
  const [status, setStatus] = useState<BurninStatus | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ tone: "ok" | "error"; message: string } | null>(null);

  const load = useCallback(async () => {
    setStatus(null);
    setError(null);
    setForbidden(false);
    try {
      setStatus(await getBurninStatus());
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(`Couldn't load burn-in status: ${describeError(e)}`);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const promote = useCallback(async () => {
    setBusy(true);
    setResult(null);
    try {
      const r = await promoteBurnin(note.trim() || undefined);
      setResult({ tone: "ok", message: `Promoted ${r.count} tension(s) to user-visible.` });
      setConfirming(false);
      setNote("");
      await load();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        setResult({
          tone: "error",
          message: `Not promotable yet — the ≥ ${pct(
            status?.threshold ?? null,
          )} gate isn't met on a large enough sample.`,
        });
        setConfirming(false);
        await load();
      } else {
        setResult({ tone: "error", message: `Promotion failed: ${describeError(e)}` });
      }
    } finally {
      setBusy(false);
    }
  }, [note, load, status]);

  const candidates = useMemo(
    () => (status ? [...status.candidates].sort((a, b) => b.impact - a.impact) : []),
    [status],
  );

  if (forbidden) {
    return (
      <EmptyState
        tone="error"
        title="Admin role required"
        description="Burn-in promotion is restricted to administrators."
      />
    );
  }

  if (error) {
    return (
      <EmptyState
        tone="error"
        title="Couldn't load burn-in status"
        description={error}
        action={{ label: "Retry", onClick: () => void load() }}
      />
    );
  }

  if (status === null) return <Spinner label="Loading burn-in status" />;

  return (
    <div className={styles.panelBody}>
      <p className={styles.panelLede}>
        A tension type is promoted to user-visible only once measured precision clears the ≥{" "}
        {pct(status.threshold)} gate on a sufficient sample. Promotion is audit-logged and
        reversible — each promoted tension can be demoted individually.
      </p>

      <BurninSummary m={status} />

      {result && <StatusLine tone={result.tone}>{result.message}</StatusLine>}

      <div className={styles.panelActions}>
        <Button
          variant="primary"
          disabled={!status.promotable}
          onClick={() => {
            setResult(null);
            setConfirming(true);
          }}
          title={
            status.promotable ? undefined : `The ≥ ${pct(status.threshold)} gate isn't met yet.`
          }
        >
          Promote {candidates.length} candidate{candidates.length === 1 ? "" : "s"}
        </Button>
        {!status.promotable && <span className={styles.hint}>Enabled once the gate is met.</span>}
      </div>

      {status.truncated && (
        <p className={styles.truncated} role="status">
          Showing the top {candidates.length} candidate{candidates.length === 1 ? "" : "s"} — list
          truncated at the display cap; more exist.
        </p>
      )}

      <h4 className={styles.cardTitle}>Candidates (impact-ordered)</h4>
      {candidates.length === 0 ? (
        <EmptyState title="No candidates" description="No tensions are waiting to be promoted." />
      ) : (
        <Table
          columns={[
            {
              key: "tension_id",
              header: "Tension",
              render: (c) => <code>{c.tension_id.slice(0, 12)}</code>,
            },
            {
              key: "ttype",
              header: "Type",
              render: (c) => <Badge tone="neutral">{c.ttype}</Badge>,
            },
            {
              key: "impact",
              header: "Impact",
              align: "right" as const,
              render: (c) => c.impact.toFixed(2),
            },
          ]}
          rows={candidates}
          rowKey={(c) => c.tension_id}
          caption="Promotion candidates"
        />
      )}

      <Modal
        open={confirming}
        onClose={() => !busy && setConfirming(false)}
        title="Promote burn-in candidates"
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirming(false)} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void promote()} disabled={busy}>
              {busy ? "Promoting…" : "Promote and audit"}
            </Button>
          </>
        }
      >
        <div className={styles.form}>
          <p className={styles.formDesc}>
            This flips {candidates.length} tension(s) to user-visible. It is recorded in the audit
            log and can be reversed by demoting each tension.
          </p>
          <label className={styles.field}>
            Note (optional — written to the audit log)
            <textarea
              value={note}
              onChange={(e) => setNote(e.target.value)}
              rows={3}
              placeholder="Context for this promotion"
              aria-label="Promotion note"
            />
          </label>
        </div>
      </Modal>
    </div>
  );
}

export function Reports() {
  return (
    <section className={styles.page}>
      <h2 className={styles.h2}>Reports</h2>
      <div className={styles.panels}>
        <Card padding="default" className={styles.panel}>
          <h3 className={styles.panelTitle}>Weekly report</h3>
          <WeeklyPanel />
        </Card>
        <Card padding="default" className={styles.panel}>
          <h3 className={styles.panelTitle}>Burn-in promotion</h3>
          <BurninPanel />
        </Card>
      </div>
    </section>
  );
}
