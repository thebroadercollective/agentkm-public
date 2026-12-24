import type { HTMLAttributes } from "react";

import styles from "./Badge.module.css";

export type BadgeTone = "neutral" | "accent" | "ok" | "warn" | "error";

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: BadgeTone;
}

/** Small status chip — tension status, queue kind, gate pass/fail, etc. */
export function Badge({ tone = "neutral", className, ...rest }: BadgeProps) {
  const cls = [styles.badge, styles[tone], className].filter(Boolean).join(" ");
  return <span className={cls} {...rest} />;
}
