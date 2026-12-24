// One turn of the Ask thread (session 138 lane L-A): the full question, the "Verified answer" label
// (OI-778 — every completed answer carries it; replaced/flagged notices are gone from the user view), the
// answer actions, the answer prose with its source marks, and the coverage note. Today a thread holds one
// turn; OI-789 conversations will stack several of these.
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import type { Citation } from "../../api/types";
import { AnswerView } from "../../components/AnswerView";
import { useDir } from "../../components/bidi";
import { formatChromeDateTime } from "../../components/chromeLocale";
import { languageName } from "../../components/sourceText";
import { Icon } from "../../components/ui";
import type { Turn } from "../askReducer";
import styles from "./AnswerTurn.module.css";
import { citeIdSet, displayAnswer, isNoEvidence, toCopyMarkdown, toCopyText } from "./answerText";
import { copyToClipboard } from "./storage";

export interface AnswerTurnProps {
  turn: Turn;
  activeCiteId: number | null;
  hoverCiteId: number | null;
  hideCitations: boolean;
  onToggleHide: () => void;
  onCiteClick: (n: number) => void;
  onCiteHover: (n: number | null) => void;
  citeLabel: (n: number) => string | undefined;
  /** Save action slot (owns its own dialog). */
  saveSlot?: ReactNode;
  /** Verify action slot (admin only; null hides it). */
  verifySlot?: ReactNode;
  /** Rendered under the answer (the second-opinion panel). */
  footer?: ReactNode;
  /** Opens the sources behind a tension callout pole's claim (review m9). */
  onClaimSources?: (claimId: string) => void;
  /** Session 141 (conversations): rendered right under the question — the follow-up's reading chip. */
  readingSlot?: ReactNode;
  /** Session 141 (conversations): extra actions at the end of the toolbar (Retry on the last turn). */
  extraActions?: ReactNode;
  /** Session 141 UIWIRE: the question as rendered (the user's text with its [n] as marks); default = `turn.query`. */
  question?: ReactNode;
}

/** A state flag that resets itself after `ms`, with the timer cleared on unmount (review m10). */
function useFlash(ms = 1600): [boolean | "fail", (v: boolean | "fail") => void] {
  const [v, setV] = useState<boolean | "fail">(false);
  const timer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );
  const flash = (next: boolean | "fail") => {
    setV(next);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      timer.current = null;
      setV(false);
    }, ms);
  };
  return [v, flash];
}

type CopyKind = "text" | "markdown";

function CopyButton({ kind, onCopy }: { kind: CopyKind; onCopy: () => Promise<boolean> }) {
  const [state, flash] = useFlash();
  const label = kind === "text" ? "Copy text" : "Copy Markdown";
  return (
    <button
      type="button"
      className={styles.action}
      onClick={async () => {
        const ok = await onCopy();
        flash(ok ? true : "fail");
      }}
    >
      <Icon name={state === true ? "check" : "copy"} size={15} />
      <span aria-live="polite">
        {state === true ? "Copied" : state === "fail" ? "Copy failed" : label}
      </span>
    </button>
  );
}

export function TraceIdChip({ traceId }: { traceId: string }) {
  const [flag, flash] = useFlash();
  const copied = flag === true;
  return (
    <span className={styles.trace}>
      <span className={styles.traceLabel}>Trace</span>
      <code className={styles.traceId} title={traceId}>
        {traceId.slice(0, 8)}
      </code>
      <button
        type="button"
        className={styles.traceCopy}
        aria-label={copied ? "Trace ID copied" : "Copy trace ID"}
        title={copied ? "Copied" : "Copy trace ID"}
        onClick={async () => {
          if (await copyToClipboard(traceId)) flash(true);
        }}
      >
        <Icon name={copied ? "check" : "copy"} size={14} />
      </button>
    </span>
  );
}

export function AnswerTurn({
  turn,
  activeCiteId,
  hoverCiteId,
  hideCitations,
  onToggleHide,
  onCiteClick,
  onCiteHover,
  citeLabel,
  saveSlot,
  verifySlot,
  footer,
  onClaimSources,
  readingSlot,
  extraActions,
  question,
}: AnswerTurnProps) {
  const { body, coverage } = displayAnswer(turn.markdown, turn.postCheck);
  // Review r1 F2: the coverage note is answer-language text (DESIGN §2.10 item 1).
  const coverageDir = useDir(turn.answerLanguage);
  const citations: Citation[] | null = turn.citations;
  // Review M2: a turn that found nothing is labelled as such — never "Verified answer" over "no information".
  const noEvidence = isNoEvidence(body, citations, turn.postCheck);
  // Review m7: copies strip only the DELIVERED cite marks (every [n] when the list is unknown).
  const citeIds = citeIdSet(citations);
  const lang = languageName(turn.answerLanguage);
  const when = formatChromeDateTime(turn.createdAt);
  const meta = [lang ? `Answered in ${lang}` : null, when].filter(Boolean).join(" · ");

  return (
    <article className={styles.turn} aria-label="Answer">
      <h2 className={styles.question} dir="auto">
        {question ?? turn.query}
      </h2>
      {readingSlot}

      <div className={styles.labelRow}>
        {noEvidence ? (
          <span className={styles.labelNeutral}>No answer found in the corpus</span>
        ) : (
          <span className={styles.label}>
            <span className={styles.seal} aria-hidden="true">
              <Icon name="check" size={13} />
            </span>
            Verified answer
          </span>
        )}
        {meta && <span className={styles.meta}>{meta}</span>}
        {turn.citationsReason === "reconstructed" && citations !== null && citations.length > 0 && (
          // Review m8: quiet, like the Inspector's note — these sources were rebuilt from the trace.
          <span className={styles.meta}>Sources rebuilt from the trace</span>
        )}
      </div>

      <div className={styles.actions} role="toolbar" aria-label="Answer actions">
        <CopyButton
          kind="text"
          onCopy={() => copyToClipboard(toCopyText(turn.markdown, turn.postCheck, citeIds))}
        />
        <CopyButton
          kind="markdown"
          onCopy={() => copyToClipboard(toCopyMarkdown(turn.markdown, turn.postCheck, citeIds))}
        />
        <button
          type="button"
          className={[styles.action, hideCitations ? styles.on : ""].filter(Boolean).join(" ")}
          aria-pressed={hideCitations}
          onClick={onToggleHide}
        >
          <span className={styles.switch} aria-hidden="true" />
          Hide citations
        </button>
        {saveSlot}
        {verifySlot}
        {turn.traceId && (
          <Link className={styles.action} to={`/inspector/${turn.traceId}`}>
            <Icon name="inspector" size={15} />
            Inspect
          </Link>
        )}
        {turn.traceId && <TraceIdChip traceId={turn.traceId} />}
        {extraActions}
      </div>

      {citations === null && (
        <p className={styles.oldNote} role="note">
          <Icon name="info" size={15} />
          Sources for this older answer can&apos;t be reconstructed. The numbers in the text show
          where it was cited.
        </p>
      )}

      <AnswerView
        markdown={body}
        citations={citations}
        pictures={turn.pictures}
        activeCiteId={activeCiteId}
        hoverCiteId={hoverCiteId}
        hideCitations={hideCitations}
        onCiteClick={onCiteClick}
        onCiteHover={onCiteHover}
        citeLabel={citeLabel}
        onClaimSources={onClaimSources}
        language={turn.answerLanguage}
      />

      {coverage && (
        <p className={styles.coverage}>
          <Icon name="info" size={14} />
          <span dir={coverageDir}>{coverage}</span>
        </p>
      )}
      {footer}
    </article>
  );
}
