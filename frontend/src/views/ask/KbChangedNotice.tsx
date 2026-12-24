// DESIGN §4.4 / §6.6: opening a conversation after the knowledge base moved (new documents, merged entities, new
// page revisions since its last turn) says so in one line — earlier answers are shown as they were, new follow-ups
// search the current knowledge base. The help text states the marker's one blind spot (a superseded document is
// noticed only through its replacement's new ingest).
import { Icon, IconButton } from "../../components/ui";
import styles from "./KbChangedNotice.module.css";

export const KB_CHANGED_TEXT =
  "New documents or merged entities since this conversation — new follow-ups search the current knowledge base; earlier answers are shown as they were.";

export const KB_CHANGED_HELP =
  "Checked when the conversation opens: newly ingested documents, entity merges and new page revisions. A document that was superseded shows up only through its replacement's new ingest.";

export function KbChangedNotice({ onDismiss }: { onDismiss: () => void }) {
  return (
    <div className={styles.notice} role="note" aria-label="The knowledge base changed">
      <Icon name="info" size={15} />
      <div className={styles.text}>
        <p className={styles.main}>{KB_CHANGED_TEXT}</p>
        <p className={styles.help}>{KB_CHANGED_HELP}</p>
      </div>
      <IconButton icon="close" label="Dismiss this notice" size="sm" onClick={onDismiss} />
    </div>
  );
}
