// Adjudication action bar: posts tension / page_diff decisions and binds keyboard
// shortcuts (M4: publish-new-revision `a`/`Enter`, keep-prior `s`; tension actions
// carry their own keys). Presentational + interaction only — the PARENT supplies each
// action's `onInvoke` (which does the POST), so this component stays testable and never
// couples to the fetch layer. Minimal UI (Wave-6a does polish).
import { useEffect } from "react";

import styles from "./AdjudicationActions.module.css";

export interface AdjudicationAction {
  /** single-character shortcut (case-insensitive), e.g. "a", "s". */
  key: string;
  label: string;
  onInvoke: () => void;
  /** the Enter key triggers the primary action (M4: publish = `a`/`Enter`). */
  primary?: boolean;
}

export interface AdjudicationActionsProps {
  actions: AdjudicationAction[];
  /** disables the buttons AND the key bindings (e.g. while a POST is in flight). */
  disabled?: boolean;
}

function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || el.isContentEditable;
}

export function AdjudicationActions({ actions, disabled = false }: AdjudicationActionsProps) {
  useEffect(() => {
    if (disabled) return;
    function onKeyDown(ev: KeyboardEvent) {
      if (ev.defaultPrevented || ev.metaKey || ev.ctrlKey || ev.altKey) return;
      if (isTypingTarget(ev.target)) return;
      let match: AdjudicationAction | undefined;
      if (ev.key === "Enter") {
        match = actions.find((a) => a.primary);
      } else if (ev.key.length === 1) {
        const k = ev.key.toLowerCase();
        match = actions.find((a) => a.key.toLowerCase() === k);
      }
      if (match) {
        ev.preventDefault();
        match.onInvoke();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [actions, disabled]);

  return (
    <div className={styles.bar} role="group" aria-label="Adjudication actions">
      {actions.map((a) => (
        <button
          key={a.key}
          type="button"
          className={a.primary ? styles.primary : styles.action}
          disabled={disabled}
          onClick={() => a.onInvoke()}
        >
          {a.label} <kbd className={styles.kbd}>{a.primary ? "a / ⏎" : a.key}</kbd>
        </button>
      ))}
    </div>
  );
}
