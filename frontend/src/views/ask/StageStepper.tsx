// OI-777: what the page shows while an answer is being made — the stages the backend reports, never the
// draft. Searching -> Reasoning (n characters) -> Writing (n characters drafted) -> (Revising) -> Checking
// citations -> Done. Steps that never ran are shown as skipped; an unknown stage appears under its own name.
import { useEffect, useState } from "react";

import type { Step } from "../askReducer";
import styles from "./StageStepper.module.css";

export interface StageStepperProps {
  steps: Step[];
  reasoningChars: number | null;
  draftChars: number;
  running: boolean;
  startedAt: number | null;
  /** Session 141 (Consolidate): the `writing_section` frame's section k of n. */
  section?: { k: number; of: number } | null;
}

const fmt = (n: number) => n.toLocaleString("en-US");

function seconds(ms: number): string {
  const s = Math.max(0, ms) / 1000;
  return s < 10 ? `${s.toFixed(1)} s` : `${Math.round(s)} s`;
}

/** Base steps that always happen server-side: a missing event for one of them is "no event", never "not needed"
 * (session 138 lane L-FIX, review m5 — citations are ALWAYS checked). */
const ALWAYS_RUN = new Set(["retrieving", "writing", "checking"]);

export function detail(
  step: Step,
  reasoningChars: number | null,
  draftChars: number,
  section: { k: number; of: number } | null = null,
): string | null {
  if (step.status === "skipped") return ALWAYS_RUN.has(step.key) ? null : "not needed";
  if (step.key === "reasoning" && reasoningChars !== null && reasoningChars > 0)
    return `${fmt(reasoningChars)} characters of reasoning`;
  if (step.key === "writing" && draftChars > 0) return `${fmt(draftChars)} characters drafted`;
  if (step.key === "revising" && step.status === "active") return "a draft failed its checks";
  if (step.key === "writing_section" && section !== null)
    return `section ${section.k} of ${section.of}`;
  return null;
}

export function StageStepper({
  steps,
  reasoningChars,
  draftChars,
  running,
  startedAt,
  section = null,
}: StageStepperProps) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    const t = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(t);
  }, [running]);

  const active = steps.find((s) => s.status === "active");
  const visible = steps.filter((s) => s.key !== "done" || s.status !== "pending");
  return (
    <div className={styles.stepper}>
      <ol className={styles.steps} aria-label="Answer progress">
        {visible.map((s) => {
          const d = detail(s, reasoningChars, draftChars, section);
          const time =
            s.status === "active" && s.startedAt !== null
              ? seconds(now - s.startedAt)
              : s.status === "done" &&
                  s.startedAt !== null &&
                  s.endedAt !== null &&
                  s.key !== "done"
                ? seconds(s.endedAt - s.startedAt)
                : null;
          return (
            <li
              key={s.key}
              className={[styles.step, styles[s.status]].join(" ")}
              aria-current={s.status === "active" ? "step" : undefined}
              data-status={s.status}
            >
              <span className={styles.dot} aria-hidden="true" />
              <span className={styles.label}>{s.label}</span>
              {d && <span className={styles.detail}>{d}</span>}
              {time && <span className={styles.time}>{time}</span>}
              <span className="visually-hidden">
                {s.status === "active"
                  ? " (in progress)"
                  : s.status === "done"
                    ? " (done)"
                    : s.status === "failed"
                      ? " (failed)"
                      : ""}
              </span>
            </li>
          );
        })}
      </ol>
      {running && (
        <p className={styles.footnote}>
          The answer appears once its citations are checked
          {startedAt !== null ? ` · ${seconds(now - startedAt)} so far` : ""}.
        </p>
      )}
      {/* One polite announcement per stage change (the per-step list is not live, so counts don't chatter). */}
      <p className="visually-hidden" role="status" aria-live="polite">
        {active ? active.label : ""}
      </p>
    </div>
  );
}
