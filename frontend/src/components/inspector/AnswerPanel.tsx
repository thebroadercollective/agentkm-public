// The question and the delivered answer at the top of the Inspector (OI-782): the full question,
// then the answer exactly as delivered (collapsible) with live [n] marks that light the matching
// entry of the shared citation rail. Session 138 lane L-I.
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import type { TraceRow } from "../../api/types";
import { displayAnswer, markedCiteIds } from "../../views/ask/answerText";
import { copyToClipboard } from "../../views/ask/storage";
import { AnswerView } from "../AnswerView";
import { CitationRail } from "../CitationRail";
import { SourcesDrawer } from "../SourcesDrawer";
import { Badge, Button, Icon, IconButton } from "../ui";
import styles from "./AnswerPanel.module.css";

export interface AnswerPanelProps {
  trace: TraceRow;
}

function fmtTime(ts: string | undefined): string | null {
  if (!ts) return null;
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleString("en-GB", {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function CopyId({ id }: { id: string }) {
  // Review m10: "copied" resets, its timer is cleared on unmount, and the copy has the shared clipboard fallback.
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );
  return (
    <span className={styles.traceId}>
      <code title={id}>{id}</code>
      <IconButton
        icon={copied ? "check" : "copy"}
        label={copied ? "Trace ID copied" : "Copy trace ID"}
        size="sm"
        onClick={async () => {
          if (!(await copyToClipboard(id))) return;
          setCopied(true);
          if (timer.current !== null) window.clearTimeout(timer.current);
          timer.current = window.setTimeout(() => {
            timer.current = null;
            setCopied(false);
          }, 1600);
        }}
      />
    </span>
  );
}

export function AnswerPanel({ trace }: AnswerPanelProps) {
  const [open, setOpen] = useState(true);
  const [citeId, setCiteId] = useState<number | null>(null);
  const [claimSources, setClaimSources] = useState<string | null>(null);
  const answer = trace.answer;
  const citations = answer?.citations ?? null;
  const time = fmtTime(trace.ts);
  // Review M4 parity with Ask: the rail lists the cites the answer text marks first.
  const markdown = answer?.markdown;
  const citedIds = useMemo(
    () => markedCiteIds(displayAnswer(markdown, undefined).body),
    [markdown],
  );

  function selectCite(n: number) {
    setCiteId(n);
    // Bring the rail into view on narrow screens, where it sits under the answer.
    const rail = document.getElementById("inspector-sources");
    if (rail && typeof rail.scrollIntoView === "function" && window.innerWidth < 1100) {
      // Review n5: honour reduced motion like the rail does.
      const reduce =
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      rail.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "nearest" });
    }
  }

  return (
    <section className={styles.panel} aria-label="Question and answer">
      <div className={styles.question}>
        <p className={styles.label}>Question</p>
        <p className={styles.questionText}>{trace.query ?? trace.router.normalized_query}</p>
        <div className={styles.meta}>
          <CopyId id={trace.trace_id} />
          {time && <span>{time}</span>}
          <span>{trace.user_id}</span>
          {trace.query_language && <span>query language {trace.query_language}</span>}
          <Link className={styles.askLink} to={`/ask/${encodeURIComponent(trace.trace_id)}`}>
            Open in Ask
          </Link>
        </div>
      </div>

      <div className={styles.answerHead}>
        <p className={styles.label}>
          Answer
          {answer && (
            <Badge tone={answer.status === "confirmed" ? "ok" : "warn"} className={styles.status}>
              {answer.status}
            </Badge>
          )}
        </p>
        {answer && (
          <Button
            variant="ghost"
            size="sm"
            aria-expanded={open}
            aria-controls="inspector-answer"
            onClick={() => setOpen((o) => !o)}
          >
            <Icon name={open ? "chevron-down" : "chevron-right"} size={16} />
            {open ? "Hide answer" : "Show answer"}
          </Button>
        )}
      </div>

      {answer === undefined && (
        <p className={styles.note}>This server does not return the answer with the trace.</p>
      )}
      {answer === null && <p className={styles.note}>No answer is stored for this trace.</p>}
      {answer && open && (
        <div id="inspector-answer" className={styles.answerGrid}>
          <div className={`prose ${styles.prose}`}>
            {citations === null && (
              <p className={styles.note} role="note">
                <Icon name="info" size={14} /> The citations for this answer were not stored and
                cannot be rebuilt exactly, so its marks are not linked to sources.
              </p>
            )}
            {answer.citations_reason === "reconstructed" && (
              <p className={styles.note}>
                <Icon name="info" size={14} /> Citations rebuilt from the trace (an answer stored
                before delivered citations were recorded).
              </p>
            )}
            {/* Review m6: null citations pass through, so the marks render as the same plain pills as Ask. */}
            <AnswerView
              markdown={answer.markdown}
              citations={citations}
              pictures={answer.pictures}
              onCiteClick={selectCite}
              activeCiteId={citeId}
              onClaimSources={setClaimSources}
              language={answer.answer_language}
            />
          </div>
          {citations && citations.length > 0 && (
            <div id="inspector-sources" className={styles.sources}>
              <CitationRail
                citations={citations}
                activeCiteId={citeId}
                onSelect={setCiteId}
                citedIds={citedIds}
              />
            </div>
          )}
        </div>
      )}
      <SourcesDrawer
        traceId={trace.trace_id}
        marker={claimSources ? `claim:${claimSources}` : null}
        onClose={() => setClaimSources(null)}
      />
    </section>
  );
}
