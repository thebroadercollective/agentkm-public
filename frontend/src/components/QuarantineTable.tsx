// Quarantine dashboard table: status filter, region drill-down, re-run action
// (FR-I13 remedy). Pure presentational — data + rerun callback via props.
//
// OI-67 — extract-gate-flagged docs are first-class rows here now. GET
// /admin/quarantine returns them ADDITIVELY (src/km/api/admin.py): a
// CITATION_FAIL flag is a SOFT gate (at EVERY rate since R-122-13 — no share of
// ungrounded claims quarantines a document), so the doc keeps its claims and stays
// `status='active'` with `quarantine_code = NULL` and the payload on its own
// `extract_gate` key. This table used to have (a) no filter that could select
// them, (b) a bare "—" in the reason column — on ~91% of live rows, since
// flagged is the majority case — and (c) a Re-run button that would enqueue
// `identify` on an active document. All three are fixed below:
//
//   a. the Status filter gains a `flagged` option (an extract-gate axis, not a
//      `documents.status` value — hence the derived predicate, not `d.status`);
//   b. a dedicated `extract-gate` column renders the gate code plus the measured
//      rate against the OI-99 `threshold` it was judged against — deliberately a
//      SEPARATE column from `reason`, mirroring the backend's non-conflation
//      (`quarantine_code` is never synthesized from the gate code);
//   c. Re-run is DISABLED on a flag-only row, with the reason in its title.
//      Re-run's semantics for a flagged active doc are an open owner decision
//      (OI-67); disabling is the conservative reading — it removes the wrong
//      action without inventing a new one. Genuinely quarantined/rejected docs
//      and region-scoped quarantines on active docs keep the button.
import { Fragment, useState } from "react";

import type { ExtractGate, QuarantineDoc } from "../api/types";
import { DocName } from "./DocName";
import { Badge } from "./ui/Badge";
import styles from "./QuarantineTable.module.css";

export interface QuarantineTableProps {
  docs: QuarantineDoc[];
  onRerun: (docId: string) => void;
}

type StatusFilter = "all" | "quarantined" | "rejected" | "flagged";

/** Is this row an extract-gate flag (as opposed to a quarantine)? */
function isFlagged(d: QuarantineDoc): boolean {
  return d.extract_gate != null;
}

/**
 * Is `POST /admin/quarantine/{id}/rerun` (which enqueues `identify`) a sensible
 * remedy for this row? Yes for a doc-level quarantine/rejection, and for a
 * region-scoped quarantine on an otherwise-active doc (the pre-existing case).
 * NO for a row that is ONLY an extract-gate flag: nothing was quarantined, the
 * claims were kept, and re-running identify would re-ingest a live document.
 */
function isRerunnable(d: QuarantineDoc): boolean {
  if (d.status === "quarantined" || d.status === "rejected") return true;
  return d.regions.length > 0;
}

function percent(v: number): string {
  return `${(v * 100).toFixed(1)}%`;
}

/** The extract-gate cell: code + whatever of the payload is present. */
function ExtractGateCell({ gate }: { gate: ExtractGate }) {
  const bits: string[] = [];
  if (gate.citation_fail_rate !== undefined) {
    bits.push(
      gate.threshold !== undefined
        ? `citation-fail ${percent(gate.citation_fail_rate)} vs threshold ${percent(gate.threshold)}`
        : `citation-fail ${percent(gate.citation_fail_rate)} (threshold not recorded — pre-OI-99)`,
    );
  } else if (gate.threshold !== undefined) {
    bits.push(`threshold ${percent(gate.threshold)}`);
  }
  if (gate.grounding_failures !== undefined && gate.raw_claims !== undefined) {
    bits.push(`${gate.grounding_failures} of ${gate.raw_claims} claims ungrounded`);
  }
  return (
    <>
      <code>{gate.code}</code>
      <div className={styles.gateDetail}>
        {bits.length > 0 ? bits.join(" · ") : "no detail recorded"}
      </div>
      <div className={styles.gateDetail}>advisory flag — claims kept, doc not quarantined</div>
    </>
  );
}

/** One drill-down region line; `region_status` keeps LOSS distinct from kept-but-degraded. */
function regionLine(r: QuarantineDoc["regions"][number]): string {
  const where =
    r.page_start === null && r.page_end === null
      ? "whole document"
      : `pages ${r.page_start ?? "?"}–${r.page_end ?? "?"}`;
  const suffix =
    r.region_status === "degraded"
      ? " (degraded — kept)"
      : r.region_status === "quarantined"
        ? " (quarantined — lost)"
        : r.region_status
          ? ` (${r.region_status})`
          : "";
  return `${where}: ${r.reason}${suffix}`;
}

export function QuarantineTable({ docs, onRerun }: QuarantineTableProps) {
  const [filter, setFilter] = useState<StatusFilter>("all");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  const visible =
    filter === "all"
      ? docs
      : filter === "flagged"
        ? docs.filter(isFlagged)
        : docs.filter((d) => d.status === filter);

  function toggle(docId: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(docId)) next.delete(docId);
      else next.add(docId);
      return next;
    });
  }

  return (
    <div>
      <label className={styles.filter}>
        Status
        <select value={filter} onChange={(e) => setFilter(e.target.value as StatusFilter)}>
          <option value="all">all</option>
          <option value="quarantined">quarantined</option>
          <option value="rejected">rejected</option>
          <option value="flagged">extract-gate flagged</option>
        </select>
      </label>
      <table className={styles.table} aria-label="Quarantined documents">
        <thead>
          <tr>
            <th>Filename</th>
            <th>Status</th>
            <th>Reason</th>
            <th>Extract-gate</th>
            <th>Chunks</th>
            <th>Regions</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {visible.map((d) => {
            const rerunnable = isRerunnable(d);
            return (
              <Fragment key={d.doc_id}>
                <tr>
                  <td className={styles.filename}>
                    <DocName name={d.filename} title={d.display_title} />
                  </td>
                  <td>
                    <Badge
                      tone={
                        d.status === "rejected"
                          ? "error"
                          : d.status === "quarantined"
                            ? "warn"
                            : "neutral"
                      }
                    >
                      {d.status}
                    </Badge>
                  </td>
                  <td>
                    <code>{d.quarantine_code ?? "—"}</code>
                  </td>
                  <td>
                    {d.extract_gate ? <ExtractGateCell gate={d.extract_gate} /> : <code>—</code>}
                  </td>
                  <td className={styles.num}>{d.chunk_count}</td>
                  <td>
                    {d.regions.length > 0 ? (
                      <button
                        type="button"
                        className={styles.expand}
                        onClick={() => toggle(d.doc_id)}
                      >
                        {d.regions.length} region{d.regions.length === 1 ? "" : "s"}{" "}
                        {expanded.has(d.doc_id) ? "▾" : "▸"}
                      </button>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td>
                    <button
                      type="button"
                      disabled={!rerunnable}
                      title={
                        rerunnable
                          ? undefined
                          : "Extract-gate flag only: this document is active and was never " +
                            "quarantined — its claims were kept. Re-run enqueues identify, " +
                            "which is the remedy for a quarantine, not for a soft citation " +
                            "gate. (OI-67: Re-run semantics for a flagged doc are an open " +
                            "owner decision.)"
                      }
                      onClick={() => {
                        // Defensive: jsdom's fireEvent bypasses the disabled
                        // suppression real browsers apply (same guard as
                        // ReviewQueue's page_diff checkbox).
                        if (!rerunnable) return;
                        if (window.confirm(`Re-run identify for ${d.filename}?`)) onRerun(d.doc_id);
                      }}
                    >
                      Re-run
                    </button>
                  </td>
                </tr>
                {expanded.has(d.doc_id) &&
                  d.regions.map((r, i) => (
                    <tr key={`${d.doc_id}-region-${i}`} className={styles.region}>
                      <td colSpan={7}>{regionLine(r)}</td>
                    </tr>
                  ))}
              </Fragment>
            );
          })}
          {visible.length === 0 && (
            <tr>
              <td colSpan={7} className={styles.empty}>
                No documents match.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}
