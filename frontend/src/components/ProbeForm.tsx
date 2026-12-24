// "Probe a document" panel (FR-R7 / AC-4): typeahead over GET /documents?q=,
// then POST /probe {trace_id, doc_id}, rendering the ProbeResult explanation.
import { useEffect, useState } from "react";

import { api, searchDocuments } from "../api/client";
import type { DocumentHit, ProbeResult } from "../api/types";
import { DocName } from "./DocName";
import { Button } from "./ui";
import styles from "./ProbeForm.module.css";

export interface ProbeFormProps {
  traceId: string;
  /** Typeahead debounce; overridable for tests. */
  debounceMs?: number;
}

function fmtScore(n: number | null): string {
  return n === null ? "—" : n.toFixed(4);
}

export function ProbeForm({ traceId, debounceMs = 300 }: ProbeFormProps) {
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<DocumentHit[]>([]);
  const [selected, setSelected] = useState<DocumentHit | null>(null);
  const [result, setResult] = useState<ProbeResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setHits([]);
      return;
    }
    let cancelled = false;
    const t = setTimeout(() => {
      searchDocuments(q)
        .then((docs) => {
          if (!cancelled) setHits(docs);
        })
        .catch(() => {
          if (!cancelled) setHits([]);
        });
    }, debounceMs);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [query, debounceMs]);

  function pick(doc: DocumentHit) {
    setSelected(doc);
    setHits([]);
    setQuery("");
  }

  async function probe() {
    if (!selected) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const r = await api<ProbeResult>("/probe", {
        method: "POST",
        body: JSON.stringify({ trace_id: traceId, doc_id: selected.doc_id }),
      });
      setResult(r);
    } catch (e) {
      setError(e instanceof Error ? e.message : "probe failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className={styles.wrap}>
      <h3 className={styles.title}>Probe a document</h3>
      <p className={styles.hint}>
        Why is a document absent from this answer? Search it by filename or title, then probe it
        against this trace&apos;s query and scores.
      </p>
      <label className={styles.search}>
        Document
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search documents…"
        />
      </label>
      {hits.length > 0 && (
        <ul className={styles.hits}>
          {hits.map((h) => (
            <li key={h.doc_id}>
              <button type="button" className={styles.hit} onClick={() => pick(h)}>
                <DocName name={h.filename} title={h.display_title} inline />
                {h.title ? ` — ${h.title}` : ""} ({h.status})
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className={styles.actions}>
        {selected && (
          <span className={styles.selected}>
            <DocName name={selected.filename} title={selected.display_title} inline /> (
            {selected.status})
          </span>
        )}
        <Button variant="primary" size="sm" onClick={probe} disabled={!selected || busy}>
          {busy ? "Probing…" : "Probe"}
        </Button>
      </div>
      {error && (
        <p className={styles.error} role="alert">
          {error}
        </p>
      )}
      {result && (
        <div className={styles.result}>
          <p className={styles.explanation}>{result.explanation}</p>
          <dl className={styles.kv}>
            <dt>document status</dt>
            <dd>{result.doc_status}</dd>
            <dt>retrievable chunks</dt>
            <dd>{result.retrievable_chunks}</dd>
            <dt>best chunk</dt>
            <dd>{result.best_chunk_id ? <code>{result.best_chunk_id}</code> : "—"}</dd>
            {Object.entries(result.arm_scores).map(([arm, score]) => (
              <ArmScore key={arm} arm={arm} score={score} />
            ))}
            <dt>rerank score</dt>
            <dd>{fmtScore(result.rerank_score)}</dd>
            <dt>would-be rank (fused)</dt>
            {/* null covers several AC-4 absence cases (not ingested, no chunks,
                below arm top-k, past the stored horizon) — the backend's
                `explanation` carries the specific wording; render plain n/a. */}
            <dd>{result.would_be_rank ?? "—"}</dd>
          </dl>
        </div>
      )}
    </section>
  );
}

function ArmScore({ arm, score }: { arm: string; score: number | null }) {
  return (
    <>
      <dt>{arm} score</dt>
      <dd>{fmtScore(score)}</dd>
    </>
  );
}
