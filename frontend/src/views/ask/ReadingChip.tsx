// The reading chip (session 141, DESIGN §4.1 + principle 3): above every follow-up answer, how the system READ the
// follow-up — its kind and the standalone query it searched for ("Reworking the previous answer — no new search" for
// a reshape; "Following up on [3], [5]" when focus sources were named). A silent misreading is the failure this
// feature introduces, so the reading is never hidden; "Not what you meant?" puts the user's text back in the
// composer for editing.
import type { AskInterpretation } from "../../api/types";
import { Icon } from "../../components/ui";
import { type CiteHandlers, CiteText } from "./CiteRefs";
import styles from "./ReadingChip.module.css";
import { readingOf } from "./conversationModel";

export interface ReadingChipProps {
  reading: AskInterpretation;
  /** Absent while the turn is still running (nothing to correct yet). */
  onNotWhatYouMeant?: () => void;
  /** Session 141 UIWIRE: the focus sources' [n] become marks (select / hover the source, as in the answer). */
  cites?: CiteHandlers | null;
}

export function ReadingChip({ reading, onNotWhatYouMeant, cites = null }: ReadingChipProps) {
  const r = readingOf(reading);
  return (
    <div className={styles.chip} role="note" aria-label="How this follow-up was read">
      <p className={styles.line}>
        <span className={styles.kind}>{r.kindLabel}</span>
        <span className={styles.main}>{r.main}</span>
        {r.focus && (
          <span className={styles.focus}>
            <CiteText text={r.focus} h={cites} />
          </span>
        )}
        {onNotWhatYouMeant && (
          <button type="button" className={styles.fix} onClick={onNotWhatYouMeant}>
            Not what you meant?
          </button>
        )}
      </p>
      {r.notes.map((n) => (
        <p key={n} className={styles.note}>
          <Icon name="info" size={14} />
          <span>{n}</span>
        </p>
      ))}
    </div>
  );
}
