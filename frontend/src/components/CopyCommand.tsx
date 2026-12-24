// A DOCUMENTED COMMAND, rendered for a human to run in a terminal.
//
// This component exists to make one ruling structurally hard to violate:
// D-IMPL-200 r5 — detectors NOTIFY the administrator; they never act, and the UI
// never acts for them. So a lever is never a button that DOES the thing; it is
// the exact command text plus (at most) a button that copies that text to the
// clipboard. The only affordance here is `Copy`, and the only thing it touches
// is the clipboard. If a future task is tempted to add an "apply" button next to
// one of these, that is the ruling it would be breaking.
import { useCallback, useRef, useState } from "react";

import { Button } from "./ui";
import styles from "./CopyCommand.module.css";

export interface CopyCommandProps {
  /** Short human label ("Quarantine the document"). */
  label?: string;
  /** The literal shell command. Rendered verbatim, selectable, never executed. */
  command: string;
  /** How to reverse the command itself, when the lever is not its own undo. */
  undo?: string;
}

async function writeClipboard(text: string): Promise<boolean> {
  // navigator.clipboard is absent in jsdom and on insecure origins; failure is a
  // non-event — the command text is on screen and selectable either way.
  try {
    const clip = navigator.clipboard as Clipboard | undefined;
    if (!clip?.writeText) return false;
    await clip.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export function CopyCommand({ label, command, undo }: CopyCommandProps) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const copy = useCallback(async () => {
    const ok = await writeClipboard(command);
    setCopied(ok);
    if (ok) {
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => setCopied(false), 2000);
    }
  }, [command]);

  return (
    <div className={styles.lever}>
      {label !== undefined && label !== "" && <p className={styles.label}>{label}</p>}
      <div className={styles.row}>
        <code className={styles.command} data-testid="copy-command">
          {command}
        </code>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void copy()}
          aria-label={`Copy command: ${command}`}
        >
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      {undo !== undefined && undo !== "" && (
        <p className={styles.undo}>
          Undo: <code>{undo}</code>
        </p>
      )}
    </div>
  );
}
