// System health / Degradations admin tab — OI-29 session B (design §6.3).
//
// WHAT THIS PANEL IS FOR. The owner's standing value, and the reason the epic exists:
// *silent fail-safe degradations must be discoverable and alertable — read persisted state,
// not just metrics.* A measured inventory found 35 degradation classes across 7 planes, of
// which 20 were surfaced NOWHERE and 14 of those were already fully persisted and read by
// nothing. This panel is one of the three surfaces that read them back, and all three render
// the SAME catalog (`km status`, `km degradations`, this) so a class can never again be
// visible in one place and invisible in another.
//
// THREE RENDERING RULES, each of which is a way the panel could otherwise lie:
//
//  1. NOTHING IS FILTERED OUT. A class with no probe renders as `unsurfaced` — visibly
//     distinct from `ok`, because a class nobody measures is not a class that is fine — and a
//     class whose probe FAILED renders as UNKNOWN, never green (design §5.2 rule 3).
//  2. COUNTS ARE LOWER BOUNDS. The writer throttles per class and N worker processes multiply
//     markers, so every count is phrased "≥" and the header says so once, loudly (§3.5 rule 2).
//     A lost-write count, when present, marks the whole window INCOMPLETE.
//  3. AN ACCEPTED RISK SHOWS ITS END CONDITION. `accepted` is the one tier that renders WARN
//     forever without turning anything red, which is exactly the shape that outlives its
//     justification unnoticed — so its expiry, its D-IMPL citation and its reversal triggers
//     are rendered WITH it, and a lapsed sign-off is called out as expired (§5.3).
//
// Admin-only surface; the tab self-gates its own 403 rather than the shell going dark
// (constraint 11).
import { useCallback, useEffect, useMemo, useState } from "react";

import { ApiError, getDegradationClass, getDegradations } from "../../api/client";
import { Badge, Card, EmptyState, Select, Spinner, StatusLine } from "../../components/ui";
import type { BadgeTone } from "../../components/ui";
import type {
  DegradationClass,
  DegradationClassDetail,
  DegradationPosture,
  DegradationsReport,
} from "../../api/types";
import styles from "./Degradations.module.css";

function describeError(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

const WINDOWS = [
  { value: "24", label: "Last 24 hours" },
  { value: "168", label: "Last 7 days" },
  { value: "720", label: "Last 30 days" },
];

/** Posture → badge tone. `unsurfaced` is neutral, never "ok" — it is an unknown, not a pass. */
const POSTURE_TONE: Record<DegradationPosture, BadgeTone> = {
  ok: "ok",
  warn: "warn",
  fail: "error",
  unsurfaced: "neutral",
};

const POSTURE_LABEL: Record<DegradationPosture, string> = {
  ok: "OK",
  warn: "WARN",
  fail: "FAIL",
  unsurfaced: "unsurfaced",
};

/** Sort order within a plane: the things that are wrong first, the unmeasured last. */
const POSTURE_RANK: Record<DegradationPosture, number> = {
  fail: 0,
  warn: 1,
  unsurfaced: 2,
  ok: 3,
};

export interface DegradationsProps {
  /** Initial window in hours; overridable for tests/deep-linking. */
  initialHours?: number;
}

export function Degradations({ initialHours = 24 }: DegradationsProps) {
  const [hours, setHours] = useState(initialHours);
  const [report, setReport] = useState<DegradationsReport | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [expanded, setExpanded] = useState<string | null>(null);
  const [detail, setDetail] = useState<DegradationClassDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setReport(null);
    try {
      setReport(await getDegradations(hours));
      setError(null);
      setForbidden(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setForbidden(true);
      else setError(describeError(e));
    }
  }, [hours]);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = useCallback(
    async (cls: DegradationClass) => {
      if (expanded === cls.id) {
        setExpanded(null);
        return;
      }
      setExpanded(cls.id);
      setDetail(null);
      setDetailError(null);
      try {
        setDetail(await getDegradationClass(cls.id, hours));
      } catch (e) {
        setDetailError(describeError(e));
      }
    },
    [expanded, hours],
  );

  // Grouped by plane, worst first inside each group — the design's §6.3 shape.
  const planes = useMemo(() => {
    const out = new Map<string, DegradationClass[]>();
    for (const c of report?.classes ?? []) {
      const list = out.get(c.plane) ?? [];
      list.push(c);
      out.set(c.plane, list);
    }
    for (const list of out.values()) {
      list.sort(
        (a, b) => POSTURE_RANK[a.posture] - POSTURE_RANK[b.posture] || a.id.localeCompare(b.id),
      );
    }
    return [...out.entries()];
  }, [report]);

  if (forbidden) {
    return (
      <section className={styles.page}>
        <h2 className={styles.heading}>System health</h2>
        <EmptyState
          tone="error"
          title="Admin role required"
          description="The degradation catalog is an admin-only surface."
        />
      </section>
    );
  }

  return (
    <section className={styles.page}>
      <div className={styles.head}>
        <h2 className={styles.heading}>System health</h2>
        <Select
          label="Window"
          value={String(hours)}
          options={WINDOWS}
          onChange={(v) => setHours(Number(v))}
        />
      </div>
      <p className={styles.intro}>
        Every known silent-degradation class, from the same catalog <code>km status</code> and{" "}
        <code>km degradations</code> render. Counts are <strong>lower bounds</strong> — ledger
        writes are throttled per class, so a rendered count is &ldquo;at least N in the
        window&rdquo;, never exact.
      </p>

      {error !== null && <StatusLine tone="error">{error}</StatusLine>}
      {report === null && error === null && <Spinner label="Loading degradation catalog…" />}

      {report !== null && (
        <>
          <div className={styles.summary} data-testid="degradations-summary">
            <SummaryTile label="FAIL" value={report.summary.fail} tone="error" />
            <SummaryTile label="WARN" value={report.summary.warn} tone="warn" />
            <SummaryTile label="OK" value={report.summary.ok} tone="ok" />
            <SummaryTile label="Unsurfaced" value={report.summary.unsurfaced} tone="neutral" />
          </div>

          {report.summary.probes_failed > 0 && (
            <StatusLine tone="warn">
              {report.summary.probes_failed} probe(s) could not run — those classes are reported as
              UNKNOWN, never OK.
            </StatusLine>
          )}
          {report.summary.ledger_writes_lost > 0 && (
            <StatusLine tone="error">
              ⚠ {report.summary.ledger_writes_lost} ledger write(s) LOST — counts in this window are
              INCOMPLETE.
            </StatusLine>
          )}

          {planes.map(([plane, classes]) => (
            <Card key={plane}>
              <h3 className={styles.plane}>{plane}</h3>
              <ul className={styles.list}>
                {classes.map((cls) => (
                  <li key={cls.id} className={styles.row} data-posture={cls.posture}>
                    <button
                      type="button"
                      className={styles.rowHead}
                      aria-expanded={expanded === cls.id}
                      onClick={() => void toggle(cls)}
                    >
                      <Badge tone={POSTURE_TONE[cls.posture]}>{POSTURE_LABEL[cls.posture]}</Badge>
                      <span className={styles.rowTitle}>{cls.title}</span>
                      <code className={styles.rowId}>{cls.id}</code>
                      {cls.tier === "accepted" && (
                        <Badge tone={cls.sign_off_expired ? "error" : "accent"}>
                          {cls.sign_off_expired ? "SIGN-OFF EXPIRED" : "ACCEPTED"}
                        </Badge>
                      )}
                    </button>
                    {cls.rendered_by !== undefined && cls.rendered_by !== cls.id && (
                      // Shared line: the posture and detail come from the OWNING class's single
                      // measurement, so say so rather than let a covered class look as though it
                      // accounted for the whole count on its own.
                      <p className={styles.events}>
                        reported by <code>{cls.rendered_by}</code>
                      </p>
                    )}
                    <p className={styles.detail}>
                      {cls.probe_ok === false
                        ? `UNKNOWN — ${cls.detail}`
                        : cls.detail || `Not surfaced yet — persists: ${cls.persists}`}
                    </p>
                    {cls.event_summary !== undefined && cls.event_summary.n > 0 && (
                      <p className={styles.events}>
                        ≥{cls.event_summary.n} event(s), last {cls.event_summary.last_ts}
                        {cls.event_summary.dropped_since_last > 0 &&
                          ` — ⚠ ${cls.event_summary.dropped_since_last} write(s) LOST`}
                      </p>
                    )}
                    {cls.tier === "accepted" && (
                      <p className={styles.accepted}>
                        Signed off {cls.dimpl ?? "(no D-IMPL cited)"}
                        {cls.expires !== null && ` · expires ${cls.expires}`}
                        {cls.reversal_triggers.length > 0 &&
                          ` · ends when: ${cls.reversal_triggers.join("; ")}`}
                      </p>
                    )}
                    {expanded === cls.id && (
                      <div className={styles.drawer}>
                        {detailError !== null && (
                          <StatusLine tone="error">{detailError}</StatusLine>
                        )}
                        {detail === null && detailError === null && <Spinner label="Loading…" />}
                        {detail !== null && detail.id === cls.id && (
                          <>
                            <p className={styles.persists}>Persisted in: {detail.persists}</p>
                            {detail.note !== "" && <p className={styles.note}>{detail.note}</p>}
                            {detail.events.length === 0 ? (
                              <p className={styles.none}>
                                {detail.shape === "S"
                                  ? "State-shaped: no ledger rows by construction — its home is its own table."
                                  : "No ledger rows in this window."}
                              </p>
                            ) : (
                              <ul className={styles.eventList}>
                                {detail.events.map((ev) => (
                                  <li key={ev.id}>
                                    <Badge
                                      tone={
                                        ev.severity === "fail"
                                          ? "error"
                                          : ev.severity === "warn"
                                            ? "warn"
                                            : "neutral"
                                      }
                                    >
                                      {ev.severity}
                                    </Badge>{" "}
                                    <span className={styles.eventTs}>{ev.ts}</span>{" "}
                                    <code>{JSON.stringify(ev.detail)}</code>
                                  </li>
                                ))}
                              </ul>
                            )}
                          </>
                        )}
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </Card>
          ))}
        </>
      )}
    </section>
  );
}

function SummaryTile({ label, value, tone }: { label: string; value: number; tone: BadgeTone }) {
  return (
    <div className={styles.tile}>
      <Badge tone={tone}>{label}</Badge>
      <span className={styles.tileValue}>{value}</span>
    </div>
  );
}
