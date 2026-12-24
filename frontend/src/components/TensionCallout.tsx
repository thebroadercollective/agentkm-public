// The ⚖ "Conflicting sources" callout rendered inside an answer (FR-R5, structural).
// Presentational only: the composer emits this block mechanically and the post-check
// guarantees coverage; this component renders the same structured data as a styled
// blockquote so a reader sees each pole's value, source, authority tier and date.
//
// Session 138 lane L-FIX (frontend review m9): a pole's [[claim:…]] provenance marker is no longer raw code
// text. With `onClaimSources` it is a source mark (the answer's own mark style) that opens the claim's sources
// pane (OI-776's drawer, the same exact-span route as a page marker); without it, a quiet inert mark. Hide
// citations hides it like every other mark.
import styles from "./TensionCallout.module.css";

export interface TensionCalloutPole {
  claim_id: string;
  /** Undefined when `synth_select`/AnswerView's parser could not resolve a
   * PoleView (backend's bare `[[claim:<id>]]` fallback — post_checks.py's
   * `_render_pole_bullet`). Renders as just the source mark in that case. */
  value?: string;
  source_title?: string;
  authority_tier?: number;
  date?: string | null;
}

export interface TensionCalloutProps {
  /** the attribute or topic the sources conflict over. */
  subject: string;
  poles: TensionCalloutPole[];
  /** Opens the sources behind a pole's claim; absent = the mark is shown but inert. */
  onClaimSources?: (claimId: string) => void;
  /** OI-786: marks hidden (display only). */
  hideCitations?: boolean;
}

function PoleMark({
  pole,
  onClaimSources,
}: {
  pole: TensionCalloutPole;
  onClaimSources?: (claimId: string) => void;
}) {
  const label = pole.source_title
    ? `Sources for this value: ${pole.source_title}`
    : "Sources for this value";
  if (!onClaimSources) {
    return (
      <span className={styles.markPlain} data-claim={pole.claim_id} title={label}>
        source
      </span>
    );
  }
  return (
    <button
      type="button"
      className={styles.mark}
      data-claim={pole.claim_id}
      aria-label={label}
      title="Show where this comes from"
      onClick={() => onClaimSources(pole.claim_id)}
    >
      source
    </button>
  );
}

function PoleLine({
  pole,
  onClaimSources,
}: {
  pole: TensionCalloutPole;
  onClaimSources?: (claimId: string) => void;
}) {
  if (pole.value === undefined) {
    return (
      <>
        <span className={styles.unresolved}>A conflicting value</span>
        <PoleMark pole={pole} onClaimSources={onClaimSources} />
      </>
    );
  }
  return (
    <>
      <strong>{pole.value}</strong> — {pole.source_title}, authority tier {pole.authority_tier}
      {pole.date ? `, ${pole.date}` : ""}
      <PoleMark pole={pole} onClaimSources={onClaimSources} />
    </>
  );
}

export function TensionCallout({
  subject,
  poles,
  onClaimSources,
  hideCitations = false,
}: TensionCalloutProps) {
  return (
    <blockquote
      className={[styles.callout, hideCitations ? styles.hideMarks : ""].filter(Boolean).join(" ")}
      aria-label="Conflicting sources"
    >
      <p className={styles.head}>
        <span className={styles.scale} aria-hidden="true">
          ⚖
        </span>{" "}
        <strong>Conflicting sources:</strong> {subject}
      </p>
      <ul className={styles.poles}>
        {poles.map((p) => (
          <li key={p.claim_id}>
            <PoleLine pole={p} onClaimSources={onClaimSources} />
          </li>
        ))}
      </ul>
    </blockquote>
  );
}
