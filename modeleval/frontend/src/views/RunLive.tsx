import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { api, ApiError } from "../api/client";
import type { Progress, RunStatus, Stage, SuiteId, SuiteProgress } from "../api/types";
import { ACTIVE_STATUSES, STAGES, SUITE_ORDER } from "../api/types";
import { Banner, Meter, StatusBadge } from "../components/bits";
import { SeverityBadge } from "../components/bits";
import { Badge, Button, EmptyState, Icon, Modal, PageHeader, Spinner, StatusLine } from "../components/ui";
import type { BadgeTone, IconName } from "../components/ui";
import { fmtElapsed, fmtInt, fmtTokens, STAGE_LABEL } from "../lib/format";
import { useLoad, usePoll } from "../lib/hooks";
import { issueDef, useRegistry } from "../lib/registry";

export const POLL_MS = 2000;

function stageIndex(s: Stage): number {
  return s === "done" ? STAGES.length : STAGES.indexOf(s);
}

/**
 * What a suite panel shows (UI review M2): the per-suite status (C7) wins over the stage, and a suite that
 * never finished on a run that stopped (failed / cancelled) is "stopped", never "in progress".
 */
export type SuiteState = "pending" | "running" | "paused" | "done" | "failed" | "skipped" | "stopped";

export function suiteState(p: SuiteProgress, run: RunStatus | undefined): SuiteState {
  if (p.status === "done" || p.stage === "done") return "done";
  if (p.status === "failed") return "failed";
  if (p.status === "skipped") return "skipped";
  if (run === "failed" || run === "cancelled") return "stopped";
  const started = p.stage !== "preflight" || p.done > 0;
  if (!started) return "pending";
  if (run === "paused") return "paused";
  return p.status === "pending" ? "pending" : "running";
}

const SUITE_LOOK: Record<SuiteState, { word: string; tone: BadgeTone; icon: IconName; step: string }> = {
  pending: { word: "Waiting", tone: "neutral", icon: "info", step: "(waiting)" },
  running: { word: "Running", tone: "accent", icon: "play", step: "(in progress)" },
  paused: { word: "Paused", tone: "warn", icon: "pause", step: "(paused here)" },
  done: { word: "Done", tone: "ok", icon: "check", step: "(finished)" },
  failed: { word: "Failed", tone: "error", icon: "error", step: "(failed here)" },
  skipped: { word: "Skipped", tone: "neutral", icon: "stop", step: "(skipped)" },
  stopped: { word: "Not finished", tone: "warn", icon: "stop", step: "(stopped here)" },
};

export function StageStepper({ stage, label, state = "running" }: { stage: Stage; label: string; state?: SuiteState }) {
  const cur = stageIndex(stage);
  const look = SUITE_LOOK[state];
  const halted = state === "failed" || state === "skipped" || state === "stopped" || state === "paused";
  return (
    <ol className="stepper" aria-label={`${label} stages`}>
      {STAGES.map((s, i) => {
        const pos = i < cur ? "done" : i === cur ? (halted ? state : state === "pending" ? "todo" : "current") : "todo";
        return (
          <li key={s} className={`step step-${pos}`} aria-current={i === cur && !halted && state !== "pending" ? "step" : undefined}>
            <span className="step-dot" aria-hidden="true">
              {pos === "done" ? <Icon name="check" size={12} /> : i === cur && halted ? <Icon name={look.icon} size={12} /> : i + 1}
            </span>
            <span className="step-label">{STAGE_LABEL[s]}</span>
            {i === cur && halted && <span className="step-word">{look.word}</span>}
            <span className="visually-hidden">{pos === "done" ? " (finished)" : i === cur ? ` ${look.step}` : ""}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** Per-call activity under the meters: model calls finished / in flight and, once enough items are done,
 * the estimated generation time left (owner request: slow hardware moves the item counter rarely). */
export function CallActivity({ p }: { p: SuiteProgress }) {
  if (p.calls_done === undefined && p.eta_s == null) return null;
  const running = p.calls_running ?? 0;
  return (
    <div className="live-activity" aria-live="polite" data-testid="call-activity">
      {p.calls_done !== undefined && (
        <p>
          Model calls: <span className="num">{fmtInt(p.calls_done)}</span> finished
          {running > 0 && (
            <>
              , <span className="num">{fmtInt(running)}</span> in flight
              {p.oldest_running_s != null && <> (longest {fmtElapsed(p.oldest_running_s)})</>}
            </>
          )}
        </p>
      )}
      {p.stage === "generate" && (p.status ?? "running") === "running" && (
        <p>
          {p.eta_s != null ? (
            <>
              About <span className="num">{fmtElapsed(p.eta_s)}</span> of generation left (estimate from the items finished
              so far; scoring follows)
            </>
          ) : (
            <span className="muted">Time remaining: shown once enough items have finished for an estimate</span>
          )}
        </p>
      )}
    </div>
  );
}

function SuitePanel({ suite, p, run }: { suite: SuiteId; p: SuiteProgress; run: RunStatus | undefined }) {
  const reg = useRegistry();
  const def = reg.suites[suite];
  const state = suiteState(p, run);
  const look = SUITE_LOOK[state];
  const over = p.out_tokens > p.plan_tokens;
  const overPct = p.plan_tokens ? Math.round(((p.out_tokens - p.plan_tokens) / p.plan_tokens) * 100) : 0;
  const issues = Object.entries(p.issues).filter(([, n]) => n > 0);
  return (
    <section className={`live-suite live-suite-${state}`} aria-labelledby={`live-${suite}`} data-testid={`live-suite-${suite}`}>
      <div className="live-suite-head">
        <h2 id={`live-${suite}`} className="section-title">
          {def.endpoint} <span className="muted">{def.title}</span>
        </h2>
        <Badge tone={look.tone}>
          <Icon name={look.icon} size={13} /> {look.word}
        </Badge>
      </div>
      <StageStepper stage={p.stage} label={def.endpoint} state={state} />
      <div className="live-meters">
        <Meter
          label={`${def.unit[0].toUpperCase()}${def.unit.slice(1)}s done`}
          value={p.done}
          max={p.total}
          detail={
            <>
              <span className="num">{fmtInt(p.done)}</span> of <span className="num">{fmtInt(p.total)}</span>
            </>
          }
        />
        <Meter
          label="Output tokens against the plan"
          value={p.out_tokens}
          max={Math.max(p.plan_tokens, 1)}
          over={over}
          detail={
            <>
              <span className="num">{fmtTokens(p.out_tokens)}</span> of <span className="num">{fmtTokens(p.plan_tokens)}</span>
              {over && <span className="warn-text"> ({overPct}% over plan)</span>}
              {!!p.calls_uncounted && (
                <span className="warn-text">
                  {" "}
                  (tokens not reported for {fmtInt(p.calls_uncounted)} {p.calls_uncounted === 1 ? "call" : "calls"})
                </span>
              )}
            </>
          }
        />
      </div>
      <CallActivity p={p} />
      <div className="live-issues" aria-live="polite">
        <p className="live-issues-title">Issues so far</p>
        {issues.length === 0 ? (
          <p className="muted">None yet.</p>
        ) : (
          <ul className="issue-counters">
            {issues.map(([id, n]) => {
              const d = issueDef(reg, suite, id);
              return (
                <li key={id} className="issue-counter" title={d?.help}>
                  {d && <SeverityBadge severity={d.severity} />}
                  <span>{d?.label ?? id}</span>
                  <span className="num issue-count">{fmtInt(n)}</span>
                </li>
              );
            })}
          </ul>
        )}
      </div>
      {p.last_error && (
        <p className="last-error">
          <Icon name="warning" size={14} /> Last error: {p.last_error}
        </p>
      )}
    </section>
  );
}

export function RunLive() {
  const { id = "" } = useParams();
  const reg = useRegistry();
  const run = useLoad(() => api.run(id), [id]);
  const prog = usePoll<Progress>(() => api.progress(id), POLL_MS, (p) => ACTIVE_STATUSES.includes(p.status), [id]);
  const [busy, setBusy] = useState(false);
  const [actError, setActError] = useState<string | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);

  const act = async (fn: (id: string) => Promise<unknown>) => {
    setBusy(true);
    setActError(null);
    try {
      await fn(id);
      prog.refresh();
    } catch (e) {
      setActError(e instanceof ApiError ? e.detail : String(e));
    } finally {
      setBusy(false);
    }
  };

  if (run.error && !run.data) {
    return <EmptyState tone="error" title="This run could not be loaded" description={run.error} action={{ label: "Try again", onClick: run.reload }} />;
  }
  const p = prog.data;
  const r = run.data;
  const status = p?.status ?? r?.status;
  const runError = p?.error ?? r?.error ?? null;
  const suites = SUITE_ORDER.filter((s) => p?.suites[s] ?? r?.suites.includes(s));

  return (
    <div className="page">
      <PageHeader
        title={r ? `${r.model_name}, ${r.quantization}` : "Run"}
        description={
          <>
            {status && <StatusBadge status={status} />}
            {p && <span className="header-meta">Elapsed {fmtElapsed(p.elapsed_s)}</span>}
            <span className="header-meta" title={`Run ID ${id} — quote it when reporting a problem with this run`}>
              Run ID <span className="mono">{id.slice(0, 8)}</span>
            </span>
          </>
        }
        actions={
          status && ACTIVE_STATUSES.includes(status) ? (
            <>
              {status === "paused" ? (
                <Button onClick={() => void act(api.resume)} disabled={busy}>
                  <Icon name="play" size={14} /> Resume
                </Button>
              ) : (
                <Button onClick={() => void act(api.pause)} disabled={busy || status === "scoring"} title={status === "scoring" ? "Scoring cannot be paused" : undefined}>
                  <Icon name="pause" size={14} /> Pause
                </Button>
              )}
              <Button variant="danger" onClick={() => setConfirmCancel(true)} disabled={busy}>
                <Icon name="stop" size={14} /> Cancel run
              </Button>
            </>
          ) : status === "complete" ? (
            <Link className="btn-link" to={`/runs/${id}`}>
              See results
            </Link>
          ) : null
        }
      />
      {actError && <StatusLine tone="error">{actError}</StatusLine>}
      {prog.error && <StatusLine tone="warn">Lost contact with kmeval ({prog.error}). Still trying every 2 seconds.</StatusLine>}
      {status === "complete" && (
        <Banner tone="info" title="The run has finished and is scored.">
          <Link to={`/runs/${id}`}>Open the results</Link> to see scores, issues and items.
        </Banner>
      )}
      {status === "queued" && (
        <Banner tone="info" title={p?.queued_behind ? "Queued behind another run on the same model." : "Queued. The runner starts it within a few seconds."}>
          {p?.queued_behind ? (
            <span data-testid="queued-behind">
              Waiting for run{" "}
              <Link to={`/runs/${p.queued_behind.id}/live`} className="mono">
                {p.queued_behind.id.slice(0, 8)}
              </Link>{" "}
              ({p.queued_behind.name || p.queued_behind.model_name}) to finish. It uses the same host, port and model, so the two
              would compete for the same inference server. This run starts by itself when that one ends. Runs on any other
              endpoint or model run in parallel.
            </span>
          ) : null}
        </Banner>
      )}
      {status === "paused" && <Banner tone="warn" title="Paused. Calls already in flight finish; no new items start until you resume." />}
      {status === "cancelled" && <Banner tone="warn" title="This run was cancelled. Finished calls are kept, but the run is not scored." />}
      {status === "failed" && (
        <Banner tone="error" title="This run stopped with an error.">
          {runError ? (
            <span className="run-error mono" data-testid="run-error">
              {runError}
            </span>
          ) : (
            "kmeval recorded no reason for this failure. The runner's log on the kmeval host has the details."
          )}
          {p?.log_tail.length ? " Call-level errors are listed in the log below." : ""}
        </Banner>
      )}

      {!p ? (
        <div className="loading">
          <Spinner /> Loading progress
        </div>
      ) : (
        <div className="live-grid">
          {suites.map((s) => {
            const sp = p.suites[s];
            return sp ? <SuitePanel key={s} suite={s} p={sp} run={status} /> : <p key={s}>{reg.suites[s].endpoint}: waiting.</p>;
          })}
        </div>
      )}

      {p && (
        <section className="section" aria-labelledby="log-title">
          <div className="section-head">
            <h2 className="section-title" id="log-title">
              Recent log
            </h2>
          </div>
          {p.log_tail.length ? (
            <pre className="log" aria-live="off">
              {p.log_tail.join("\n")}
            </pre>
          ) : (
            <p className="muted">No errors or retries so far.</p>
          )}
        </section>
      )}

      <Modal
        open={confirmCancel}
        onClose={() => setConfirmCancel(false)}
        title="Cancel this run?"
        footer={
          <>
            <Button variant="ghost" onClick={() => setConfirmCancel(false)}>
              Keep running
            </Button>
            <Button
              variant="danger"
              onClick={() => {
                setConfirmCancel(false);
                void act(api.cancel);
              }}
            >
              Cancel run
            </Button>
          </>
        }
      >
        <p>Calls already made are kept, but the run stops and will not be scored. A cancelled run cannot be resumed.</p>
      </Modal>
    </div>
  );
}
