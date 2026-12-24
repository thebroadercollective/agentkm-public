import { useId } from "react";
import type { MouseEvent, ReactNode } from "react";

import { Icon } from "./Icon";
import styles from "./Modal.module.css";
import { useDialogFocus } from "./useDialogFocus";

export interface ModalProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  /** Panel width: "md" (32rem, default) or "lg" (48rem, e.g. a passage view). */
  size?: "md" | "lg";
}

/**
 * Confirmation / form dialog. Escape and backdrop click both close; clicks
 * inside the panel never reach the backdrop. Focus: the panel takes focus on
 * open, Tab is trapped inside it, and focus returns to the opener on close
 * (useDialogFocus).
 */
export function Modal({ open, onClose, title, children, footer, size = "md" }: ModalProps) {
  const titleId = useId();
  const { panelRef, onKeyDown } = useDialogFocus(open, onClose);

  if (!open) return null;

  const onBackdropClick = (e: MouseEvent<HTMLDivElement>) => {
    if (e.target === e.currentTarget) onClose();
  };

  return (
    <div className={styles.backdrop} data-testid="modal-backdrop" onClick={onBackdropClick}>
      <div
        ref={panelRef}
        className={[styles.panel, size === "lg" ? styles.lg : ""].filter(Boolean).join(" ")}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onKeyDown={onKeyDown}
      >
        <div className={styles.header}>
          <h2 id={titleId} className={styles.title}>
            {title}
          </h2>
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
