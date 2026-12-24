// Retrieval-trace detail tables: router, per-arm candidates, fused list (selected vs
// below-cutoff), rerank scores, cutoff params, timings, and the raw jsonb. Renders the pinned
// trace jsonb shapes (wave-3b plan, "Trace jsonb shapes"). Session 138 lane L-I: the sections
// sit under tabs (one panel at a time) and read the Apparatus tokens.
import { useState } from "react";

import type { TraceFusionEntry, TraceRow } from "../api/types";
import { Tabs } from "./ui";
import styles from "./TraceTables.module.css";

export interface TraceTablesProps {
  trace: TraceRow;
  /** chunk_id -> DELIVERED cite number (from the answer's citations). When absent the cite
   * column shows the trace's own retrieval numbering, marked "#n". */
  deliveredCites?: Map<string, number>;
  /** Initial tab (tests, deep links). */
  initialTab?: TraceTabId;
}

export type TraceTabId = "router" | "arms" | "fusion" | "rerank" | "params" | "raw";

const TABS: { id: TraceTabId; label: string }[] = [
  { id: "router", label: "Router" },
  { id: "arms", label: "Arms" },
  { id: "fusion", label: "Fusion" },
  { id: "rerank", label: "Rerank" },
  { id: "params", label: "Parameters" },
  { id: "raw", label: "Raw" },
];

function score4(n: number): string {
  return n.toFixed(4);
}

function armRanks(entry: TraceFusionEntry): string {
  return Object.entries(entry.arm_ranks)
    .map(([arm, rank]) => `${arm}#${rank}`)
    .join(" ");
}

function FusionTable({
  label,
  entries,
  cite,
}: {
  label: string;
  entries: TraceFusionEntry[];
  cite: (chunkId: string) => string;
}) {
  return (
    <div className={styles.scroll}>
      <table className={styles.table} aria-label={label}>
        <thead>
          <tr>
            <th>Chunk</th>
            <th className={styles.num}>rrf_score</th>
            <th>Arm ranks</th>
            <th>Cite</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((e) => (
            <tr key={e.chunk_id}>
              <td>
                <code>{e.chunk_id}</code>
              </td>
              <td className={styles.num}>{e.rrf_score.toFixed(6)}</td>
              <td>{armRanks(e)}</td>
              <td className={styles.cite}>{cite(e.chunk_id)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function TraceTables({ trace, deliveredCites, initialTab = "router" }: TraceTablesProps) {
  const [tab, setTab] = useState<TraceTabId>(initialTab);
  const { router, stages } = trace;
  // Synthesis traces append tagged page/tension rows to `selected`; only chunk rows are passages.
  const selected = trace.selected.filter((s) => typeof s.chunk_id === "string");
  const rerankQuery = stages.rerank_query;
  const rerankQueryLanguage = stages.rerank_query_language;
  // Silent unless the rerank ran against a DIFFERENT string: with the lever off (or fail-open
  // fired) rerank_query IS the normalized query, and repeating it would be noise.
  const rerankQueryDiffers = !!rerankQuery && rerankQuery !== router.normalized_query;
  // Session 111 lane ppl: under query_mode "per_passage_language" the translation scored ONLY
  // the passages in its language — say how many, so the line is not read as "the whole rerank
  // ran on the translation".
  const passageQuery = stages.rerank_model?.passage_query;
  const perPassageNote =
    passageQuery && passageQuery.n_translated > 0
      ? ` — scored ${passageQuery.n_translated} of ${passageQuery.n_translated + passageQuery.n_original} passages; the other ${passageQuery.n_original} used the normalized query`
      : "";
  const selectedIds = new Set(selected.map((s) => s.chunk_id));
  const retrievalCite = new Map(selected.map((s) => [s.chunk_id, s.cite_id]));
  const cite = (chunkId: string): string => {
    const d = deliveredCites?.get(chunkId);
    if (d !== undefined) return `[${d}]`;
    if (deliveredCites) return "";
    const r = retrievalCite.get(chunkId);
    return r !== undefined ? `#${r}` : "";
  };
  const fusedSelected = stages.fusion.filter((f) => selectedIds.has(f.chunk_id));
  const fusedBelow = stages.fusion.filter((f) => !selectedIds.has(f.chunk_id));

  return (
    <div className={styles.wrap}>
      <Tabs
        tabs={TABS.map((t) => ({ id: `trace-${t.id}`, label: t.label }))}
        activeId={`trace-${tab}`}
        onChange={(id) => setTab(id.replace(/^trace-/, "") as TraceTabId)}
        aria-label="Trace details"
      />
      <div
        role="tabpanel"
        id={`tabpanel-trace-${tab}`}
        aria-labelledby={`tab-trace-${tab}`}
        className={styles.panel}
      >
        {tab === "router" && (
          <dl className={styles.kv}>
            <dt>normalized query</dt>
            <dd>{router.normalized_query}</dd>
            <dt>language</dt>
            <dd>{router.query_language}</dd>
            <dt>path</dt>
            <dd>{router.path}</dd>
          </dl>
        )}

        {tab === "arms" && (
          <div className={styles.armGrid}>
            {Object.entries(stages.arms).map(([arm, candidates]) => (
              <div key={arm} className={styles.scroll}>
                <table className={styles.table} aria-label={arm}>
                  <caption>
                    {arm} <span className={styles.count}>{candidates.length}</span>
                  </caption>
                  <thead>
                    <tr>
                      <th className={styles.num}>Rank</th>
                      <th>Chunk</th>
                      <th className={styles.num}>Score</th>
                    </tr>
                  </thead>
                  <tbody>
                    {candidates.map((c) => (
                      <tr key={c.chunk_id}>
                        <td className={styles.num}>{c.rank}</td>
                        <td>
                          <code>{c.chunk_id}</code>
                        </td>
                        <td className={styles.num}>{score4(c.score)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ))}
          </div>
        )}

        {tab === "fusion" && (
          <>
            <h4 className={styles.h4}>Selected ({fusedSelected.length})</h4>
            <FusionTable label="Fused — selected" entries={fusedSelected} cite={cite} />
            <p className={styles.cutoffLine} aria-hidden="true">
              <span>cutoff</span>
            </p>
            <h4 className={styles.h4}>Below cutoff ({fusedBelow.length})</h4>
            <FusionTable label="Fused — below cutoff" entries={fusedBelow} cite={cite} />
          </>
        )}

        {tab === "rerank" && (
          <div className={styles.scroll}>
            <table className={styles.table} aria-label="Rerank scores">
              <thead>
                <tr>
                  <th>Chunk</th>
                  <th className={styles.num}>Score</th>
                  <th>Kept</th>
                </tr>
              </thead>
              <tbody>
                {stages.rerank.map((r) => (
                  <tr
                    key={r.chunk_id}
                    className={r.score < stages.cutoff.tau ? styles.belowFloor : undefined}
                  >
                    <td>
                      <code>{r.chunk_id}</code>
                    </td>
                    <td className={styles.num}>{score4(r.score)}</td>
                    <td className={styles.kept}>{selectedIds.has(r.chunk_id) ? "✓" : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {tab === "params" && (
          <>
            <p className={styles.params}>
              {`τ = ${stages.cutoff.tau} · keep_top = ${stages.cutoff.keep_top} · kept = ${stages.cutoff.kept} · ef_search = ${stages.ef_search} · iterative_scan = ${stages.iterative_scan ?? "off"}`}
            </p>
            {rerankQueryDiffers && (
              <p className={styles.params}>
                {`rerank query = ${rerankQuery}${rerankQueryLanguage ? ` (${rerankQueryLanguage})` : ""}${perPassageNote}`}
              </p>
            )}
            <ul className={styles.timings}>
              {Object.entries(stages.timings_ms).map(([stage, ms]) => (
                <li key={stage}>{`${stage}: ${Math.round(ms * 10) / 10} ms`}</li>
              ))}
            </ul>
          </>
        )}

        {tab === "raw" && (
          <pre className={styles.raw} aria-label="Raw trace">
            {JSON.stringify(
              {
                router: trace.router,
                stages: trace.stages,
                selected: trace.selected,
                post_check: trace.answer?.post_check ?? null,
              },
              null,
              2,
            )}
          </pre>
        )}
      </div>
    </div>
  );
}
