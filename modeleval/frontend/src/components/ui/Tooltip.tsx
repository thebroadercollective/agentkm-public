import { useId } from "react";
import type { ReactElement, ReactNode } from "react";
import { cloneElement } from "react";

import styles from "./Tooltip.module.css";

export interface TooltipProps {
  /** The tooltip text. */
  content: ReactNode;
  /** One focusable element (button, link); it gets aria-describedby. */
  children: ReactElement<{ "aria-describedby"?: string }>;
  side?: "top" | "bottom" | "right";
}

/**
 * CSS-only tooltip: shown on hover and on keyboard focus within the wrapper,
 * linked to its trigger by aria-describedby so screen readers read it too.
 * No portal and no JS positioning; keep the content short.
 */
export function Tooltip({ content, children, side = "top" }: TooltipProps) {
  const id = useId();
  return (
    <span className={[styles.wrap, styles[side]].join(" ")}>
      {cloneElement(children, { "aria-describedby": id })}
      <span role="tooltip" id={id} className={styles.tip}>
        {content}
      </span>
    </span>
  );
}
