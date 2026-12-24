import { Icon } from "./Icon";
import type { IconName } from "./Icon";
import styles from "./Toast.module.css";

export type ToastTone = "info" | "ok" | "warn" | "error";

export interface ToastProps {
  tone?: ToastTone;
  message: string;
  onDismiss: () => void;
}

const GLYPH: Record<ToastTone, IconName> = {
  info: "info",
  ok: "check",
  warn: "warning",
  error: "error",
};

/**
 * Transient floating notification for an action outcome ("Tension resolved.",
 * "Publish failed: …"). Presentational only: the consumer owns show/dismiss
 * timing and positioning (e.g. a fixed corner stack).
 */
export function Toast({ tone = "info", message, onDismiss }: ToastProps) {
  return (
    <div
      className={[styles.toast, styles[tone]].join(" ")}
      role={tone === "error" ? "alert" : "status"}
    >
      <span className={styles.glyph}>
        <Icon name={GLYPH[tone]} size={16} />
      </span>
      <span className={styles.message}>{message}</span>
      <button type="button" className={styles.dismiss} onClick={onDismiss} aria-label="Dismiss">
        <Icon name="close" size={16} />
      </button>
    </div>
  );
}
