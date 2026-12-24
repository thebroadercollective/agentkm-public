// Tensions table (AC-3 admin evidence surface + Wave 6a A5 adjudication).
// Row expand reveals the contradiction poles with their quotes AND (if the
// Tensions view passes `renderActions`) the adjudication action bar for that
// tension — expansion is single-row (accordion) in the Tensions view, so at
// most one AdjudicationActions instance (and its keyboard bindings) is ever
// mounted at a time. Otherwise pure presentational: rows + expandedPoles map
// come from the Tensions view (which fetches detail on expand).
import { Fragment, type ReactNode } from "react";

import type { Tension, TensionPole } from "../api/types";
import { DocName } from "./DocName";
import { Badge, type BadgeTone } from "./ui";
import styles from "./TensionTable.module.css";

export interface TensionTableProps {
  tensions: Tension[];
  /** tension_id -> fetched poles (present once a row has been expanded). */
  expandedPoles: Record<string, TensionPole[] | undefined>;
  onToggle: (tensionId: string) => void;
  /** Rendered inside the expanded row, below the poles — the Tensions view
   * wires in AdjudicationActions here for the currently expanded tension. */
  renderActions?: (tension: Tension) => ReactNode;
}

function statusTone(status: string): BadgeTone {
  switch (status) {
    case "resolved":
      return "ok";
    case "irreconcilable":
      return "error";
    case "acknowledged":
      return "accent";
    default:
      return "neutral"; // open
  }
}

const COLS = 7;

export function TensionTable({
  tensions,
  expandedPoles,
  onToggle,
  renderActions,
}: TensionTableProps) {
  return (
    <table className={styles.table} aria-label="Tensions">
      <thead>
        <tr>
          <th></th>
          <th>Type</th>
          <th>Status</th>
          <th>Visibility</th>
          <th>Impact</th>
          <th>Entities</th>
          <th>Rationale</th>
        </tr>
      </thead>
      <tbody>
        {tensions.map((t) => {
          const isOpen = t.tension_id in expandedPoles;
          const poles = expandedPoles[t.tension_id];
          return (
            <Fragment key={t.tension_id}>
              <tr className={isOpen ? styles.focused : undefined}>
                <td>
                  <button
                    type="button"
                    className={styles.expand}
                    aria-expanded={isOpen}
                    onClick={() => onToggle(t.tension_id)}
                  >
                    {isOpen ? "▾" : "▸"}
                  </button>
                </td>
                <td>
                  {t.ttype}
                  {t.needs_reeval && <span className={styles.flag}> (needs re-eval)</span>}
                </td>
                <td>
                  <Badge tone={statusTone(t.status)}>{t.status}</Badge>
                  {t.dismissed_spurious && (
                    <Badge tone="warn" className={styles.dismissedBadge}>
                      dismissed
                    </Badge>
                  )}
                </td>
                <td>
                  <Badge tone={t.visibility === "user" ? "accent" : "neutral"}>
                    {t.visibility}
                  </Badge>
                </td>
                <td className={styles.num}>{t.impact.toFixed(2)}</td>
                <td className={styles.num}>{t.entity_ids.length}</td>
                <td>{t.engine_rationale}</td>
              </tr>
              {isOpen && (
                <tr className={styles.detail}>
                  <td colSpan={COLS}>
                    {poles === undefined ? (
                      <span className={styles.loading}>Loading poles…</span>
                    ) : poles.length === 0 ? (
                      <span className={styles.loading}>No poles.</span>
                    ) : (
                      <ul className={styles.poles}>
                        {poles.map((p) => (
                          <li key={p.claim_id}>
                            <span className={styles.pole}>
                              {p.modality}/{p.polarity}
                            </span>{" "}
                            <q>{p.quote}</q> = <b>{p.value_display ?? p.value_raw}</b>{" "}
                            <span className={styles.src}>
                              — <DocName name={p.doc_title} title={p.display_title} inline /> (tier{" "}
                              {p.authority_tier}
                              {p.advisory ? ", advisory" : ""})
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {renderActions && <div className={styles.actions}>{renderActions(t)}</div>}
                  </td>
                </tr>
              )}
            </Fragment>
          );
        })}
        {tensions.length === 0 && (
          <tr>
            <td colSpan={COLS} className={styles.empty}>
              No tensions match.
            </td>
          </tr>
        )}
      </tbody>
    </table>
  );
}
