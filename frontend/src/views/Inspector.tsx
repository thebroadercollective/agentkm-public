// Retrieval inspector (FR-R6/R7; session 138 lane L-I, plan PLAN-UI-r1 §4): loads /traces/{id}
// and shows the full question and delivered answer (OI-782), then the retrieval story as the
// pipeline it is, the detail tables under tabs, and the "probe a document" panel (AC-4).
// Without a trace id: what the page is for plus the caller's recent questions.
import { type FormEvent, useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { ApiError } from "../api/client";
import { getTrace } from "../api/endpoints";
import type { TraceRow } from "../api/types";
import { ProbeForm } from "../components/ProbeForm";
import { TraceTables } from "../components/TraceTables";
import { AnswerPanel } from "../components/inspector/AnswerPanel";
import { RecentTraces } from "../components/inspector/RecentTraces";
import { RetrievalStory } from "../components/inspector/RetrievalStory";
import { buildTraceModel } from "../components/inspector/traceModel";
import { Button, EmptyState, PageHeader, Spinner } from "../components/ui";
import styles from "./Inspector.module.css";
import { ConversationTurnPanel } from "./InspectorConversation";

/** chunk_id -> delivered cite number, from the answer's citations (chunk-backed ones only). */
function deliveredCiteMap(trace: TraceRow): Map<string, number> | undefined {
  const cites = trace.answer?.citations;
  if (!cites) return undefined;
  const m = new Map<string, number>();
  for (const c of cites) {
    if (!("kind" in c)) m.set(c.chunk_id, c.cite_id);
    else if (c.kind === "chunk") m.set(c.ref_id, c.cite_id);
  }
  return m;
}

export function Inspector() {
  const { traceId } = useParams<{ traceId: string }>();
  const navigate = useNavigate();
  const [trace, setTrace] = useState<TraceRow | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [lookup, setLookup] = useState("");

  useEffect(() => {
    setTrace(null);
    setError(null);
    if (!traceId) return;
    let cancelled = false;
    getTrace(traceId)
      .then((t) => {
        if (!cancelled) setTrace(t);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        if (e instanceof ApiError && e.status === 404) setError("trace not found");
        else setError(e instanceof Error ? e.message : "failed to load trace");
      });
    return () => {
      cancelled = true;
    };
  }, [traceId]);

  const model = useMemo(() => (trace ? buildTraceModel(trace) : null), [trace]);
  const deliveredCites = useMemo(() => (trace ? deliveredCiteMap(trace) : undefined), [trace]);

  function onLookup(e: FormEvent) {
    e.preventDefault();
    const id = lookup.trim();
    if (id) {
      navigate(`/inspector/${encodeURIComponent(id)}`);
      setLookup("");
    }
  }

  return (
    <div className={styles.page}>
      <PageHeader
        title="Retrieval inspector"
        description="Why an answer used what it used, step by step."
        actions={
          <form className={styles.lookup} onSubmit={onLookup} role="search">
            <label htmlFor="inspector-trace-id" className="visually-hidden">
              Trace ID
            </label>
            <input
              id="inspector-trace-id"
              className={styles.input}
              value={lookup}
              onChange={(e) => setLookup(e.target.value)}
              placeholder="Trace ID"
              spellCheck={false}
              autoComplete="off"
            />
            <Button type="submit" variant="secondary" disabled={!lookup.trim()}>
              Load
            </Button>
          </form>
        }
      />

      {error && (
        <EmptyState
          tone="error"
          title={error === "trace not found" ? "Trace not found" : "Could not load the trace"}
          description={
            error === "trace not found"
              ? `No trace ${traceId ?? ""} is visible to you: it does not exist, or it belongs to another user.`
              : error
          }
        />
      )}

      {!traceId && !error && <RecentTraces />}

      {traceId && !trace && !error && (
        <div className={styles.loading}>
          <Spinner label="Loading trace" />
        </div>
      )}

      {trace && model && (
        <>
          <AnswerPanel trace={trace} />
          {/* Session 141 (DESIGN §10): a conversation turn's reading, history, sources and budget; nothing for a
              single-shot trace. */}
          <ConversationTurnPanel trace={trace} />
          <RetrievalStory trace={trace} model={model} />
          <section className={styles.details} aria-labelledby="trace-details-heading">
            <h2 id="trace-details-heading" className={styles.h2}>
              Trace details
            </h2>
            <TraceTables trace={trace} deliveredCites={deliveredCites} />
          </section>
          <ProbeForm traceId={trace.trace_id} />
        </>
      )}
    </div>
  );
}
