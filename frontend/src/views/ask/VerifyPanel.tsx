// OI-785 (R-138-13): a machine second opinion on an answer. Admin-only; the server calls the km-verify
// gateway alias from a gitignored config. When that alias is EXTERNAL the question, answer and cited
// passages leave the network, so the first call is confirmed with that sentence. The result is labelled
// "Second opinion from <model>" and is never called "verified" (the one label that word belongs to is the
// pipeline's own "Verified answer").
// Session 139 (verifier-v2): each claim is judged on ACCURACY (accurate / inaccurate + the correct information /
// disputed / unknown to the verifier) and RELEVANCE to the question (relevant / tangential / not relevant). The
// verifier does not see the corpus. Rows stored under verifier-v1 keep their single verdict badge.
import { useEffect, useId, useState } from "react";

import { ApiError } from "../../api/client";
import { listVerifications, verifyAnswer } from "../../api/endpoints";
import type {
  VerificationResult,
  VerifyConfig,
  VerifyRelevance,
  VerifyVerdict,
  VerifyVerdictLabel,
} from "../../api/types";
import { CHROME_LOCALE } from "../../components/chromeLocale";
import { Button, Modal, Spinner } from "../../components/ui";
import styles from "./VerifyPanel.module.css";

/** Config state as the page knows it: loading, unavailable (no endpoint / not admin), or the server's config. */
export type VerifyConfigState =
  | { kind: "loading" }
  | { kind: "unavailable"; reason: string }
  | { kind: "ready"; config: VerifyConfig };

export const VERDICT_LABELS: Record<VerifyVerdictLabel, string> = {
  supported: "Supported",
  unsupported: "Not supported",
  contradicted: "Contradicted",
  unverifiable: "Can't tell",
};

/** verifier-v2 accuracy badge: label + style key. */
export function accuracyBadge(v: VerifyVerdict): { label: string; tone: string } {
  if (v.accuracy === "yes") return { label: "Accurate", tone: "supported" };
  if (v.accuracy === "no") return { label: "Inaccurate", tone: "contradicted" };
  if (v.indeterminate_reason === "disputed") return { label: "Disputed", tone: "unsupported" };
  return { label: "Unknown to verifier", tone: "neutral" };
}

export const RELEVANCE_LABELS: Record<VerifyRelevance, string> = {
  yes: "Relevant",
  tangential: "Tangential",
  no: "Not relevant",
};

function relevanceBadge(v: VerifyVerdict): { label: string; tone: string } {
  if (!v.relevance) return { label: "Relevance not judged", tone: "neutral" };
  const tone =
    v.relevance === "yes" ? "supported" : v.relevance === "tangential" ? "neutral" : "unsupported";
  return { label: RELEVANCE_LABELS[v.relevance], tone };
}

function isV2(v: VerifyVerdict): boolean {
  return v.accuracy !== undefined;
}

/** "12 claims · 9 accurate · 1 inaccurate · 1 disputed · 1 unknown · 10 relevant · 1 tangential · 1 not relevant",
 * zero counts left out. */
export function verdictTally(verdicts: VerifyVerdict[]): string {
  const v2 = verdicts.filter(isV2);
  if (v2.length === 0) return "";
  const count = (pred: (v: VerifyVerdict) => boolean) => v2.filter(pred).length;
  const parts: [number, string][] = [
    [count((v) => v.accuracy === "yes"), "accurate"],
    [count((v) => v.accuracy === "no"), "inaccurate"],
    [
      count((v) => v.accuracy === "indeterminate" && v.indeterminate_reason === "disputed"),
      "disputed",
    ],
    [
      count((v) => v.accuracy === "indeterminate" && v.indeterminate_reason !== "disputed"),
      "unknown",
    ],
    [count((v) => v.relevance === "yes"), "relevant"],
    [count((v) => v.relevance === "tangential"), "tangential"],
    [count((v) => v.relevance === "no"), "not relevant"],
  ];
  const head = `${v2.length} claim${v2.length === 1 ? "" : "s"}`;
  return [head, ...parts.filter(([n]) => n > 0).map(([n, l]) => `${n} ${l}`)].join(" · ");
}

/** A claim a tester should look at: not judged accurate, or not relevant. verifier-v1 rows: anything not supported. */
export function isIssue(v: VerifyVerdict): boolean {
  if (!isV2(v)) return v.verdict !== "supported";
  return v.accuracy !== "yes" || v.relevance === "no";
}

export function verifyDisabledReason(state: VerifyConfigState): string | null {
  if (state.kind === "loading") return "Checking the second-opinion setup…";
  if (state.kind === "unavailable") return state.reason;
  if (!state.config.enabled) return "No second-opinion model is configured on this server.";
  return null;
}

function providerName(cfg: VerifyConfig): string {
  return cfg.provider?.trim() || "the configured provider";
}

export interface VerifyButtonProps {
  traceId: string;
  state: VerifyConfigState;
  onResult: (r: VerificationResult) => void;
  onBusy: (busy: boolean) => void;
  onError: (detail: string) => void;
  busy: boolean;
}

/** The "Verify this answer" action with its disabled reason and the external-provider confirmation. */
export function VerifyButton({
  traceId,
  state,
  onResult,
  onBusy,
  onError,
  busy,
}: VerifyButtonProps) {
  const [confirming, setConfirming] = useState(false);
  const reason = verifyDisabledReason(state);
  const reasonId = useId();

  const run = async () => {
    setConfirming(false);
    onBusy(true);
    try {
      onResult(await verifyAnswer(traceId));
    } catch (e) {
      onError(
        e instanceof ApiError && e.status === 409
          ? /phase|restart/i.test(e.message)
            ? "The second-opinion model is not served right now (the server is in the wrong phase, or its dispatcher needs a restart)."
            : "The second-opinion model is not configured."
          : e instanceof Error
            ? e.message
            : "The second opinion failed.",
      );
    } finally {
      onBusy(false);
    }
  };

  const onClick = () => {
    if (state.kind !== "ready" || !state.config.enabled) return;
    if (state.config.external) setConfirming(true);
    else void run();
  };

  return (
    <>
      {/* Review m2: the disabled reason is a tooltip (on the wrapper — a disabled button gets no hover) and the
          button's description for assistive tech, never an inline line of toolbar clutter. */}
      <span className={styles.verifyWrap} title={reason ?? undefined}>
        <Button
          size="sm"
          variant="ghost"
          onClick={onClick}
          disabled={reason !== null || busy}
          aria-describedby={reason ? reasonId : undefined}
        >
          {busy ? <Spinner size="sm" label="Asking for a second opinion" /> : null}
          Verify this answer
        </Button>
        {reason && (
          <span id={reasonId} className="visually-hidden">
            {reason}
          </span>
        )}
      </span>
      {state.kind === "ready" && (
        <Modal
          open={confirming}
          onClose={() => setConfirming(false)}
          title="Send this answer outside the network?"
          footer={
            <>
              <Button variant="ghost" onClick={() => setConfirming(false)}>
                Cancel
              </Button>
              <Button variant="primary" onClick={() => void run()}>
                Send to {providerName(state.config)}
              </Button>
            </>
          }
        >
          <p className={styles.confirmText}>
            This sends the question, the answer
            {state.config.include_sources ? " and the cited passages" : ""} to{" "}
            <strong>{providerName(state.config)}</strong>, outside your network. The reply is a
            machine second opinion, recorded with this answer and in the audit log.
          </p>
        </Modal>
      )}
    </>
  );
}

export interface VerifyResultsProps {
  traceId: string;
  isAdmin: boolean;
  /** A fresh result from this session (shown first). */
  latest: VerificationResult | null;
  error: string | null;
}

/** The second-opinion panel under the answer: the latest result (fresh, or the newest stored one). */
export function VerifyResults({ traceId, isAdmin, latest, error }: VerifyResultsProps) {
  const [stored, setStored] = useState<VerificationResult | null>(null);
  const [issuesOnly, setIssuesOnly] = useState(false);

  useEffect(() => {
    setStored(null);
    setIssuesOnly(false); // review MAJOR-1: a new trace starts unfiltered
    if (!isAdmin) return;
    let cancelled = false;
    listVerifications(traceId)
      .then((rows) => {
        if (!cancelled && Array.isArray(rows) && rows.length > 0) setStored(rows[0]);
      })
      .catch(() => {
        /* no stored opinions, or the endpoint is not deployed: show nothing */
      });
    return () => {
      cancelled = true;
    };
  }, [traceId, isAdmin]);

  const result = latest ?? stored;
  if (error) {
    return (
      <p className={styles.error} role="alert">
        Second opinion failed: {error}
      </p>
    );
  }
  if (!result) return null;
  const nIssues = result.verdicts.filter(isIssue).length;
  // review MAJOR-1: the filter applies only while its control is shown (a stale tick never hides every claim)
  const canFilter = nIssues > 0 && nIssues < result.verdicts.length;
  const filtering = issuesOnly && canFilter;
  const tally = verdictTally(result.verdicts);
  const who = [result.provider, result.engine_identity].filter(Boolean).join(" · ") || result.alias;
  return (
    <section className={styles.panel} aria-label="Second opinion">
      <header className={styles.head}>
        <h3 className={styles.title}>Second opinion from {who}</h3>
        <span className={styles.when}>
          {new Date(result.created_at).toLocaleString(CHROME_LOCALE)}
          {result.external ? " · sent outside the network" : ""}
          {result.include_sources
            ? " · with the cited passages as context"
            : result.sources_omitted_reason
              ? " · judged without sources (none could be sent for this answer)"
              : " · judged on the verifier's own knowledge (it does not see the corpus)"}
        </span>
      </header>
      {result.summary && <p className={styles.summary}>{result.summary}</p>}
      {result.parse_error && (
        <p className={styles.note}>The reply could not be read as per-statement verdicts.</p>
      )}
      {tally && <p className={styles.tally}>{tally}</p>}
      {canFilter && (
        <label className={styles.filter}>
          <input
            type="checkbox"
            checked={issuesOnly}
            onChange={(e) => setIssuesOnly(e.target.checked)}
          />{" "}
          Show only claims that are not accurate or not relevant ({nIssues})
        </label>
      )}
      {result.verdicts.length > 0 && (
        <ul className={styles.verdicts}>
          {result.verdicts.map((v, i) => {
            if (filtering && !isIssue(v)) return null; // keyed on the original index (review NIT-6)
            const cites = v.cite_ids.map((n) => (
              <span key={n} className={styles.cite}>
                {n}
              </span>
            ));
            if (!isV2(v)) {
              const label = v.verdict ?? "unverifiable";
              return (
                <li key={i} className={styles.verdict}>
                  <span className={styles.badges}>
                    <span className={[styles.badge, styles[label] ?? ""].join(" ")}>
                      {VERDICT_LABELS[label] ?? label}
                    </span>
                  </span>
                  <div className={styles.claim}>
                    <p className={styles.claimText}>
                      {v.claim}
                      {cites}
                    </p>
                    {v.note && <p className={styles.claimNote}>{v.note}</p>}
                  </div>
                </li>
              );
            }
            const acc = accuracyBadge(v);
            const rel = relevanceBadge(v);
            return (
              <li key={i} className={styles.verdict}>
                <span className={styles.badges}>
                  <span
                    className={[styles.badge, styles[acc.tone] ?? ""].join(" ")}
                    title="Factual accuracy"
                  >
                    {acc.label}
                  </span>
                  <span
                    className={[styles.badge, styles.badgeQuiet, styles[rel.tone] ?? ""].join(" ")}
                    title="Relevance to the question"
                  >
                    {rel.label}
                  </span>
                </span>
                <div className={styles.claim}>
                  <p className={styles.claimText}>
                    {v.claim}
                    {cites}
                  </p>
                  {v.accuracy === "no" && (
                    <p className={styles.correction}>
                      <span className={styles.correctionLabel}>Correction:</span>{" "}
                      {v.correction || "the verifier gave no correction."}
                    </p>
                  )}
                  {v.accuracy_note && <p className={styles.claimNote}>{v.accuracy_note}</p>}
                  {v.relevance_note && (
                    <p className={styles.claimNote}>
                      <span className={styles.noteLabel}>Relevance:</span> {v.relevance_note}
                    </p>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
