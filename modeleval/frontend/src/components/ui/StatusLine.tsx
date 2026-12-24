import type { ReactNode } from "react";

import { Icon } from "./Icon";
import type { IconName } from "./Icon";
import styles from "./StatusLine.module.css";

export type StatusTone = "info" | "ok" | "warn" | "error";

export interface StatusLineProps {
  tone?: StatusTone;
  children: ReactNode;
}

const GLYPH: Record<StatusTone, IconName> = {
  info: "info",
  ok: "check",
  warn: "warning",
  error: "error",
};

/** Inline, persistent status message for an optimistic action ("Saved.",
 * "Publishing…", "Save failed: …"). `error` uses `role="alert"` (assertive,
 * announced immediately); other tones use `role="status"` (polite). */
export function StatusLine({ tone = "info", children }: StatusLineProps) {
  return (
    <p
      className={[styles.line, styles[tone]].join(" ")}
      role={tone === "error" ? "alert" : "status"}
    >
      <span className={styles.glyph}>
        <Icon name={GLYPH[tone]} size={16} />
      </span>
      <span>{children}</span>
    </p>
  );
}
