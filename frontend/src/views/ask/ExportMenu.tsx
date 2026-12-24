// OI-805 (R-141-28): the export control of the conversation header and of EVERY turn's head — one "Export" button
// that opens a short menu of formats (Markdown, a self-contained web page, a PDF rendered on the server).
import { useEffect, useId, useRef, useState } from "react";

import type { ExportFormat } from "../../api/endpoints";
import { Button } from "../../components/ui/Button";
import styles from "./ExportMenu.module.css";

/** The menu's formats, in order (a constant here, not in api/endpoints, so a test that mocks the endpoints module
 * still renders the menu). */
export const EXPORT_FORMATS: readonly { format: ExportFormat; label: string }[] = [
  { format: "md", label: "Markdown" },
  { format: "html", label: "Web page (HTML)" },
  { format: "pdf", label: "PDF" },
];

export interface ExportMenuProps {
  onExport: (format: ExportFormat) => void;
  disabled?: boolean;
  /** The toggle's accessible name (the visible text is "Export"). */
  label?: string;
}

export function ExportMenu({ onExport, disabled = false, label = "Export" }: ExportMenuProps) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement | null>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  useEffect(() => {
    if (open) wrapRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
  }, [open]);

  return (
    <span
      className={styles.wrap}
      ref={wrapRef}
      onKeyDown={(e) => {
        if (e.key === "Escape" && open) {
          e.stopPropagation();
          setOpen(false);
          wrapRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
        }
      }}
    >
      <Button
        size="sm"
        variant="ghost"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={label}
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
      >
        Export ▾
      </Button>
      {open && (
        <div className={styles.menu} role="menu" id={menuId} aria-label={label}>
          {EXPORT_FORMATS.map(({ format, label: text }) => (
            <button
              key={format}
              type="button"
              role="menuitem"
              className={styles.item}
              onClick={() => {
                setOpen(false);
                onExport(format);
              }}
            >
              {text}
            </button>
          ))}
        </div>
      )}
    </span>
  );
}
