import type { ReactNode } from "react";

import { Button } from "./Button";
import styles from "./EmptyState.module.css";
import { Icon } from "./Icon";

export interface EmptyStateAction {
  label: string;
  onClick: () => void;
}

export interface EmptyStateProps {
  title: string;
  description?: ReactNode;
  action?: EmptyStateAction;
  tone?: "neutral" | "error";
}

/** Every view's empty/error placeholder: "no rows", "403", "failed to load". */
export function EmptyState({ title, description, action, tone = "neutral" }: EmptyStateProps) {
  return (
    <div className={[styles.empty, styles[tone]].join(" ")}>
      {tone === "error" && (
        <span className={styles.glyph}>
          <Icon name="error" size={22} />
        </span>
      )}
      <p className={styles.title}>{title}</p>
      {description && <p className={styles.description}>{description}</p>}
      {action && (
        <Button variant="secondary" size="sm" onClick={action.onClick}>
          {action.label}
        </Button>
      )}
    </div>
  );
}
