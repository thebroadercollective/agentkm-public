import type { HTMLAttributes } from "react";

import styles from "./Card.module.css";

export interface CardProps extends HTMLAttributes<HTMLDivElement> {
  /** "none" for content that manages its own edges (e.g. a Table). */
  padding?: "default" | "none";
}

/** Bordered, lightly-elevated surface — the generic content container. */
export function Card({ padding = "default", className, ...rest }: CardProps) {
  const cls = [styles.card, padding === "none" ? styles.none : "", className]
    .filter(Boolean)
    .join(" ");
  return <div className={cls} {...rest} />;
}
