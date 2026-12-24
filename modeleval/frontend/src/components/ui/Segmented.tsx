import type { KeyboardEvent } from "react";

import styles from "./Segmented.module.css";

export interface SegmentedOption<V extends string = string> {
  value: V;
  label: string;
}

export interface SegmentedProps<V extends string = string> {
  options: SegmentedOption<V>[];
  value: V;
  onChange: (value: V) => void;
  "aria-label": string;
  size?: "sm" | "md";
}

/**
 * Segmented control: a small set of mutually exclusive options (view modes,
 * time windows). Radio-group semantics; arrow keys move the selection and
 * only the selected segment is in the tab order.
 */
export function Segmented<V extends string = string>({
  options,
  value,
  onChange,
  "aria-label": ariaLabel,
  size = "md",
}: SegmentedProps<V>) {
  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>, i: number) => {
    let next = -1;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") next = (i + 1) % options.length;
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp")
      next = (i - 1 + options.length) % options.length;
    if (next < 0) return;
    e.preventDefault();
    onChange(options[next].value);
    const group = e.currentTarget.parentElement;
    group?.querySelectorAll<HTMLButtonElement>("button")[next]?.focus();
  };

  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      className={[styles.group, size === "sm" ? styles.sm : ""].filter(Boolean).join(" ")}
    >
      {options.map((o, i) => {
        const checked = o.value === value;
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={checked}
            tabIndex={checked ? 0 : -1}
            className={[styles.segment, checked ? styles.checked : ""].filter(Boolean).join(" ")}
            onClick={() => onChange(o.value)}
            onKeyDown={(e) => onKeyDown(e, i)}
          >
            {o.label}
          </button>
        );
      })}
    </div>
  );
}
