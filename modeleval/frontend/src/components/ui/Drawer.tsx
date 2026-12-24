import { useId } from "react";
import type { MouseEvent, ReactNode } from "react";

import styles from "./Drawer.module.css";
import { Icon } from "./Icon";
import { useDialogFocus } from "./useDialogFocus";

export interface DrawerProps {
  open: boolean;
  onClose: () => void;
  title: string;
  children: ReactNode;
  /** Optional line under the title (e.g. a document name). */
  subtitle?: ReactNode;
  footer?: ReactNode;
  /** Panel width in px on wide screens (full width under 600px). Default 420. */
  width?: number;
}

/**
 * Right-side panel (sources drawer, details). Same dialog contract as Modal:
 * Escape and backdrop click close it, focus is trapped while open and returns
 * to the opener on close.
 */
export function Drawer({
  open,
  onClose,
  title,
  subtitle,
  children,
  footer,
  width = 420,
}: DrawerProps) {
  const titleId = useId();
  const { panelRef, onKeyDown } = useDialogFocus(open, onClose);

  if (!open) return null;

  const onBackdropClick = (e: MouseEvent<HTMLDivElement>) => {
    if (e.target === e.currentTarget) onClose();
  };

  return (
    <div className={styles.backdrop} data-testid="drawer-backdrop" onClick={onBackdropClick}>
      <div
        ref={panelRef}
        className={styles.panel}
        style={{ width: `min(${width}px, 100vw)` }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        <div className={styles.header}>
          <div className={styles.heading}>
            <h2 id={titleId} className={styles.title}>
              {title}
            </h2>
            {subtitle && <div className={styles.subtitle}>{subtitle}</div>}
          </div>
          <button type="button" className={styles.close} onClick={onClose} aria-label="Close">
            <Icon name="close" size={18} />
          </button>
        </div>
        <div className={styles.body}>{children}</div>
        {footer && <div className={styles.footer}>{footer}</div>}
      </div>
    </div>
  );
}
