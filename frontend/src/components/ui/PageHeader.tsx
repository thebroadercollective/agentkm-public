import type { ReactNode } from "react";

import styles from "./PageHeader.module.css";

export interface PageHeaderProps {
  title: ReactNode;
  /** One plain sentence under the title (optional). */
  description?: ReactNode;
  /** Page-level actions, right-aligned (buttons, a trace-id field, ...). */
  actions?: ReactNode;
  /** Extra row under the header (tabs, filters). */
  children?: ReactNode;
}

/** The content area's header: title + page actions, ruled off from the body. */
export function PageHeader({ title, description, actions, children }: PageHeaderProps) {
  return (
    <header className={styles.header}>
      <div className={styles.row}>
        <div className={styles.heading}>
          <h1 className={styles.title}>{title}</h1>
          {description && <p className={styles.description}>{description}</p>}
        </div>
        {actions && <div className={styles.actions}>{actions}</div>}
      </div>
      {children && <div className={styles.extra}>{children}</div>}
    </header>
  );
}
