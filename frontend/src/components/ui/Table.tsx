import type { ReactNode } from "react";

import styles from "./Table.module.css";

export interface TableColumn<T> {
  key: string;
  header: ReactNode;
  align?: "left" | "right";
  render?: (row: T) => ReactNode;
}

export interface TableProps<T> {
  columns: TableColumn<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  caption?: string;
  emptyMessage?: string;
  onRowClick?: (row: T) => void;
}

/** Generic data table primitive — queues, tensions, admin lists. Caller owns
 * data fetching/sorting; this renders columns x rows plus an empty state. */
export function Table<T>({
  columns,
  rows,
  rowKey,
  caption,
  emptyMessage = "No rows.",
  onRowClick,
}: TableProps<T>) {
  return (
    <div className={styles.wrap}>
      <table
        className={[styles.table, onRowClick ? styles.clickable : ""].filter(Boolean).join(" ")}
        aria-label={caption}
      >
        {/* Hidden by clipping, not by an offset: `left: -9999px` gave a right-to-left page a 10,000-pixel
            horizontal scroll (session 142 lane E-UI, PUS-P5-X5; kit/rtl_screens.mjs). */}
        {caption && <caption className="visually-hidden">{caption}</caption>}
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c.key} className={c.align === "right" ? styles.right : undefined}>
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const key = rowKey(row);
            return (
              <tr
                key={key}
                tabIndex={onRowClick ? 0 : undefined}
                role={onRowClick ? "button" : undefined}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                onKeyDown={
                  onRowClick
                    ? (e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          onRowClick(row);
                        }
                      }
                    : undefined
                }
              >
                {columns.map((c) => (
                  <td key={c.key} className={c.align === "right" ? styles.right : undefined}>
                    {c.render
                      ? c.render(row)
                      : String((row as Record<string, unknown>)[c.key] ?? "")}
                  </td>
                ))}
              </tr>
            );
          })}
          {rows.length === 0 && (
            <tr>
              <td colSpan={columns.length} className={styles.empty}>
                {emptyMessage}
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
