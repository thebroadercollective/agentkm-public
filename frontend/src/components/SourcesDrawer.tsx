// OI-776 sources pane: a right-side Drawer listing the source documents behind one page
// marker ([[c:<cluster_id>]] / [[claim:<id>]] / [[rel:<id>]]), from GET /pages/{id}/sources?marker= — or, for a tension
// callout pole inside an answer, GET /answers/{trace_id}/sources?marker= (session 138 L-FIX, review m9).
// Each row offers "Open passage" (the cited span, highlighted). Review M5: there is no document route yet, so
// no "Open document" action (it opened a passage under a document's name); the Ask rail says the same.
import { useContext, useEffect, useState } from "react";

import { ApiError } from "../api/client";
import { getAnswerSources, getPageSources } from "../api/endpoints";
import type { PageSource } from "../api/types";
import { LanguageDirections, dirFor } from "./bidi";
import { DocName } from "./DocName";
import { PassageModal, type PassageTarget } from "./PassageModal";
import { useScope } from "./scope/ScopeContext";
import { MARKER_GONE } from "./sourceGone";
import { Badge } from "./ui/Badge";
import { Button } from "./ui/Button";
import { Drawer } from "./ui/Drawer";
import { EmptyState } from "./ui/EmptyState";
import { Spinner } from "./ui/Spinner";
import styles from "./SourcesDrawer.module.css";

export interface SourcesDrawerProps {
  /** The page the marker is on — or, with `traceId`, omitted. */
  pageId?: string;
  /** The answer the marker is in (a tension callout pole). */
  traceId?: string;
  /** `c:<cluster_id>`, `claim:<claim_id>` or (a page) `rel:<relation_id>`; null = closed. */
  marker: string | null;
  onClose: () => void;
}

type State =
  | { kind: "loading" }
  | { kind: "ok"; sources: PageSource[]; truncated: boolean; gone: boolean }
  | { kind: "unavailable" }
  | { kind: "error"; message: string };

export function SourcesDrawer({ pageId, traceId, marker, onClose }: SourcesDrawerProps) {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [passage, setPassage] = useState<PassageTarget | null>(null);
  const dirs = useContext(LanguageDirections);
  // W11-DEL D-04 (REVIEW-DEL7 m-7): in the team corpus a marker whose fact or cluster left the store says so; scope
  // `mine` keeps today's words.
  const { scope } = useScope();

  useEffect(() => {
    if (marker === null) return;
    let cancelled = false;
    setState({ kind: "loading" });
    const req = traceId ? getAnswerSources(traceId, marker) : getPageSources(pageId ?? "", marker);
    Promise.resolve(req)
      .then((r) => {
        if (cancelled) return;
        const sources = Array.isArray(r?.sources) ? r.sources : [];
        setState({
          kind: "ok",
          sources,
          truncated: Boolean(r?.truncated),
          gone: r?.gone === true,
        });
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        // Endpoint not deployed yet (404/405) -> a quiet "unavailable", not an error wall.
        if (e instanceof ApiError && (e.status === 404 || e.status === 405)) {
          setState({ kind: "unavailable" });
        } else {
          setState({ kind: "error", message: e instanceof Error ? e.message : String(e) });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [pageId, traceId, marker]);

  const kind = marker?.startsWith("claim:") ? "claim" : "statement";

  return (
    <>
      <Drawer
        open={marker !== null}
        onClose={onClose}
        title="Sources"
        subtitle={`Where this ${kind} comes from`}
        width={460}
      >
        {state.kind === "loading" && <Spinner label="Loading sources" />}
        {state.kind === "unavailable" && (
          <EmptyState
            title="Sources are not available yet"
            description={
              traceId
                ? "This server cannot list the sources behind this value."
                : "This server cannot list the sources behind a page marker."
            }
          />
        )}
        {state.kind === "error" && (
          <EmptyState title="Could not load sources" description={state.message} tone="error" />
        )}
        {state.kind === "ok" &&
          state.sources.length === 0 &&
          (state.gone && scope !== "mine" ? (
            <EmptyState title={MARKER_GONE.title} description={MARKER_GONE.text} />
          ) : (
            <EmptyState
              title="No sources found"
              description="No active claim backs this marker (it may have been superseded)."
            />
          ))}
        {state.kind === "ok" && state.sources.length > 0 && (
          <ol className={styles.list} aria-label="Source documents">
            {state.sources.map((s, i) => (
              <li key={`${s.claim_id ?? s.relation_id}-${i}`} className={styles.item}>
                <div className={styles.titleRow}>
                  <span className={styles.docTitle}>
                    <DocName name={s.doc_title || "untitled document"} title={s.display_title} />
                  </span>
                  {s.primary && <Badge tone="accent">primary</Badge>}
                  {s.advisory && <Badge tone="warn">advisory</Badge>}
                </div>
                <p className={styles.meta}>
                  {[s.page !== null ? `p.${s.page}` : null, s.language].filter(Boolean).join(" · ")}
                </p>
                {s.excerpt && (
                  <blockquote
                    className={styles.excerpt}
                    lang={s.language ?? undefined}
                    dir={dirFor(s.language, dirs)}
                  >
                    {s.excerpt}
                  </blockquote>
                )}
                <div className={styles.actions}>
                  <Button
                    size="sm"
                    disabled={!s.chunk_id}
                    onClick={() =>
                      s.chunk_id &&
                      setPassage({
                        chunkId: s.chunk_id,
                        span: { start: s.span_start, end: s.span_end },
                        title: s.doc_title || "Passage",
                        displayTitle: s.display_title,
                        docId: s.doc_id,
                      })
                    }
                  >
                    Open passage
                  </Button>
                </div>
              </li>
            ))}
          </ol>
        )}
        {state.kind === "ok" && state.truncated && (
          <p className={styles.note}>More sources exist than are listed.</p>
        )}
      </Drawer>
      <PassageModal target={passage} onClose={() => setPassage(null)} />
    </>
  );
}
