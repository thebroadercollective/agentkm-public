// R-141-21 (API-CONTRACT v1.4 §8): the server read a follow-up as a NEW, unrelated topic. R-141-25 (1.5 §9): when the
// interpreter read it, the question is PAUSED and `choice` offers "Start a new chat" / "Continue in this thread"; when
// the late document rule read it (R-141-29), the turn already answered;
// this banner says, in the server's plain words (the answer language), that a new chat is more accurate, and offers
// one: "Start new chat" opens a new conversation with the question already in the composer. Non-blocking: it sits
// on its turn and can be dismissed. The full reading measured the cost of continuing (carried history lowers answer
// quality on topic switches), which is why it is a notice and not a silent reading.
import { useDir } from "../../components/bidi";
import { Button, Icon, IconButton } from "../../components/ui";
import type { TurnNotice } from "../../api/types";
import styles from "./TopicSwitchNotice.module.css";

export function TopicSwitchNotice({
  notice,
  onStartNew,
  onDismiss,
  choice,
  live = false,
}: {
  notice: TurnNotice;
  /** R-141-25: the question was PAUSED at the switch (nothing ran past the interpreter) — the two-choice prompt. The
   * question is answered only after one of these; it is in no thread until then. */
  choice?: { onNewChat: () => void; onContinue: () => void; busy?: boolean };
  /** The running turn's instance: announced politely to assistive tech when it appears (review F4). A stored
   * turn's banner stays a static note. */
  live?: boolean;
  /** Absent while the turn is still running (a new chat would cancel it). */
  onStartNew?: () => void;
  onDismiss?: () => void;
}) {
  // The message is server text in the answer language (API-CONTRACT 1.4 §8); a right-to-left language (fa) needs its
  // direction on the sentence, or its full stops land on the wrong side. The buttons are English chrome and keep the
  // page's direction (Farsi DESIGN §2.10 item 1: a dir next to every lang on content).
  const messageDir = useDir(notice.language);
  return (
    <div
      className={styles.notice}
      role={live ? "status" : "note"}
      aria-live={live ? "polite" : undefined}
      aria-label="New topic"
      lang={notice.language || undefined}
      data-notice={notice.kind}
    >
      <Icon name="info" size={15} />
      <p className={styles.main} dir={messageDir}>
        {notice.message}
      </p>
      {choice && (
        <div className={styles.choices} role="group" aria-label="How to continue">
          <Button size="sm" variant="primary" onClick={choice.onNewChat} disabled={choice.busy}>
            Start a new chat
          </Button>
          <Button size="sm" variant="secondary" onClick={choice.onContinue} disabled={choice.busy}>
            Continue in this thread
          </Button>
        </div>
      )}
      {!choice && onStartNew && (
        <Button size="sm" variant="secondary" onClick={onStartNew}>
          Start new chat
        </Button>
      )}
      {onDismiss && (
        <IconButton icon="close" label="Dismiss this notice" size="sm" onClick={onDismiss} />
      )}
    </div>
  );
}
