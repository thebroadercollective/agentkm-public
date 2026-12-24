// Admin > Answer quality (OI-778): post-check outcomes over a window, from
// GET /admin/answer-stats?days=N. The user view no longer shows "replaced" /
// "flagged" notices; this is where those outcomes (and why) are reviewed.
import { useEffect, useState } from "react";

import { ApiError } from "../../api/client";
import { getAnswerStats } from "../../api/endpoints";
import type { AdminAnswerStats, AnswerStatus } from "../../api/types";
import { Badge, type BadgeTone } from "../../components/ui/Badge";
import { EmptyState } from "../../components/ui/EmptyState";
import { Segmented } from "../../components/ui/Segmented";
import { Spinner } from "../../components/ui/Spinner";
import styles from "./AnswerQuality.module.css";

type Days = "1" | "7" | "30";

const WINDOWS = [
  { value: "1" as Days, label: "24 hours" },
  { value: "7" as Days, label: "7 days" },
  { value: "30" as Days, label: "30 days" },
];

const STATUS_ORDER: AnswerStatus[] = ["confirmed", "replaced", "flagged", "appended"];

const STATUS_TEXT: Record<AnswerStatus, { tone: BadgeTone; meaning: string }> = {
  confirmed: { tone: "ok", meaning: "The first draft passed every citation check." },
  replaced: { tone: "warn", meaning: "The draft failed the checks and was regenerated." },
  flagged: { tone: "error", meaning: "Statements without a resolvable citation were removed." },
  appended: { tone: "neutral", meaning: "A tension note was appended to a passing answer." },
};

const REASON_TEXT: Record<string, string> = {
  unresolved_citation: "A citation did not resolve to a source",
  draft_uncited_sentence: "The first draft had an uncited sentence",
  uncited_sentence: "A sentence carried no citation",
  zero_assertion: "The answer made no checkable assertion",
  tension_appended: "A tension note was appended",
  page_only: "Answered from synthesised pages only",
  context_trim: "The context was trimmed to fit",
  empty_selection: "No passage was selected",
  synthesis_context_overflow: "The synthesis context overflowed",
  regenerated: "The draft was regenerated",
};

function pct(n: number, total: number): string {
  return total > 0 ? `${((n / total) * 100).toFixed(1)}%` : "n/a";
}

export function AnswerQuality() {
  const [days, setDays] = useState<Days>("7");
  const [stats, setStats] = useState<AdminAnswerStats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let cancelled = false;
    setStats(null);
    setError(null);
    setUnavailable(false);
    getAnswerStats(Number(days))
      .then((s) => {
        if (!cancelled) setStats(s);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        if (e instanceof ApiError && e.status === 403) setForbidden(true);
        else if (e instanceof ApiError && (e.status === 404 || e.status === 405))
          setUnavailable(true);
        else setError(e instanceof Error ? e.message : String(e));
      });
    return () => {
      cancelled = true;
    };
  }, [days]);

  if (forbidden) return <p className={styles.error}>Admin role required.</p>;

  const reasons = stats
    ? Object.entries(stats.reasons ?? {}).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    : [];
  const perDay = stats && Array.isArray(stats.per_day) ? stats.per_day : [];

  return (
    <section className={styles.section}>
      <div className={styles.head}>
        <h2 className={styles.h2}>Answer quality</h2>
        <Segmented
          aria-label="Time window"
          size="sm"
          options={WINDOWS}
          value={days}
          onChange={setDays}
        />
      </div>
      <p className={styles.lede}>
        How answers fared in the post-answer citation check. Users see only a verified answer; the
        outcomes behind it are recorded here.
      </p>

      {error && <EmptyState title="Could not load answer stats" description={error} tone="error" />}
      {unavailable && (
        <EmptyState
          title="Answer stats are not available yet"
          description="This server does not provide GET /admin/answer-stats."
        />
      )}
      {!error && !unavailable && !stats && <Spinner label="Loading answer stats" />}

      {stats && (
        <>
          <dl className={styles.totals}>
            <div>
              <dt>Answers</dt>
              <dd>{stats.total}</dd>
            </div>
            <div>
              <dt>Regenerated</dt>
              <dd>
                {stats.regenerated}
                <span className={styles.share}> {pct(stats.regenerated, stats.total)}</span>
              </dd>
            </div>
            <div>
              <dt>Flagged</dt>
              <dd>
                {stats.by_status?.flagged ?? 0}
                <span className={styles.share}>
                  {" "}
                  {pct(stats.by_status?.flagged ?? 0, stats.total)}
                </span>
              </dd>
            </div>
          </dl>

          <h3 className={styles.h3}>By outcome</h3>
          <div className={styles.tableWrap}>
            <table className={styles.table} aria-label="Answers by outcome">
              <thead>
                <tr>
                  <th>Outcome</th>
                  <th>Meaning</th>
                  <th className={styles.num}>Answers</th>
                  <th className={styles.num}>Share</th>
                </tr>
              </thead>
              <tbody>
                {STATUS_ORDER.map((st) => {
                  const n = stats.by_status?.[st] ?? 0;
                  return (
                    <tr key={st}>
                      <td>
                        <Badge tone={STATUS_TEXT[st].tone}>{st}</Badge>
                      </td>
                      <td>{STATUS_TEXT[st].meaning}</td>
                      <td className={styles.num}>{n}</td>
                      <td className={styles.num}>{pct(n, stats.total)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <h3 className={styles.h3}>By reason</h3>
          <div className={styles.tableWrap}>
            <table className={styles.table} aria-label="Answers by reason">
              <thead>
                <tr>
                  <th>Reason</th>
                  <th>Meaning</th>
                  <th className={styles.num}>Answers</th>
                </tr>
              </thead>
              <tbody>
                {reasons.map(([reason, n]) => (
                  <tr key={reason}>
                    <td>
                      <code>{reason}</code>
                    </td>
                    <td>{REASON_TEXT[reason] ?? ""}</td>
                    <td className={styles.num}>{n}</td>
                  </tr>
                ))}
                {reasons.length === 0 && (
                  <tr>
                    <td colSpan={3} className={styles.empty}>
                      No reasons recorded in this window.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <p className={styles.note}>An answer can carry several reasons, so counts can overlap.</p>

          {perDay.length > 1 && (
            <>
              <h3 className={styles.h3}>By day</h3>
              <div className={styles.tableWrap}>
                <table className={styles.table} aria-label="Answers by day">
                  <thead>
                    <tr>
                      <th>Day</th>
                      <th className={styles.num}>Answers</th>
                      <th className={styles.num}>Replaced</th>
                      <th className={styles.num}>Flagged</th>
                    </tr>
                  </thead>
                  <tbody>
                    {perDay.map((d) => (
                      <tr key={d.day}>
                        <td>{d.day}</td>
                        <td className={styles.num}>{d.total}</td>
                        <td className={styles.num}>{d.replaced}</td>
                        <td className={styles.num}>{d.flagged}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </section>
  );
}
