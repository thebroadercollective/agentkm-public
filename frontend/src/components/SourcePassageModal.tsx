// "Open passage" (session 138 lane L-A): the whole cited passage in a modal, the cited span highlighted and
// scrolled into view (chunk / point / claim-row cites, GET /chunks/{id}/view), or — for a knowledge-page cite —
// the page's lead paragraph with the sources behind it (GET /pages/{id}/sources, OI-776) and a link to the page.
import { useContext, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";

import { api, chunkView } from "../api/client";
import { personalSafeImageUrl } from "../api/scope";
import { getPageSources } from "../api/endpoints";
import type { ChunkView, PageSource } from "../api/types";
import type { PageMeta } from "../pages/PageView";
import { LanguageDirections, dirFor } from "./bidi";
import { DocName } from "./DocName";
import { useScope } from "./scope/ScopeContext";
import styles from "./SourcePassageModal.module.css";
import { type GoneState, goneCopy, goneProbeDocId, goneState } from "./sourceGone";
import { sourcePicture } from "./sourcePicture";
import { excerptWindow, languageName, pageLead } from "./sourceText";
import { Badge, Modal, Spinner } from "./ui";

export type SourcePassageTarget =
  | {
      kind: "chunk";
      citeId: number;
      chunkId: string;
      span?: { start: number; end: number };
      title: string;
      /** R-147-197: the document's stored title (the heading, with the file name beside it). */
      displayTitle?: string | null;
      /** Already-loaded view (the rail fetched it); the modal fetches when absent. */
      view?: ChunkView | null;
      /** The document the cite names (W11-DEL D-04: sent with the request in the team corpus only). */
      docId?: string | null;
    }
  | { kind: "page"; citeId: number; pageId: string; title: string; pageKind: string | null };

export interface SourcePassageModalProps {
  target: SourcePassageTarget | null;
  onClose: () => void;
}

function ChunkPassage({ target }: { target: Extract<SourcePassageTarget, { kind: "chunk" }> }) {
  const [view, setView] = useState<ChunkView | null>(target.view ?? null);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState<GoneState | null>(null);
  const markRef = useRef<HTMLElement | null>(null);
  const dirs = useContext(LanguageDirections);
  const { scope } = useScope();
  const spanStart = target.span?.start;
  const spanEnd = target.span?.end;

  useEffect(() => {
    if (view) return;
    let cancelled = false;
    const span =
      spanStart !== undefined && spanEnd !== undefined
        ? { start: spanStart, end: spanEnd }
        : undefined;
    const docId = goneProbeDocId(target.docId, scope);
    const req =
      docId !== undefined
        ? chunkView(target.chunkId, span, { docId })
        : span !== undefined
          ? chunkView(target.chunkId, span)
          : chunkView(target.chunkId);
    req
      .then((v) => !cancelled && setView(v))
      .catch((e: unknown) => {
        if (cancelled) return;
        // PUS-P5-X2: a source no longer in his store (deleted, or replaced by a re-index or a re-sync); W11-DEL DEL-7
        // (D-04): a passage that left the shared store (removed, or updated in place).
        const g = goneState(e, scope);
        if (g !== null) setGone(g);
        else setError(e instanceof Error ? e.message : "failed");
      });
    return () => {
      cancelled = true;
    };
  }, [view, target.chunkId, target.docId, spanStart, spanEnd, scope]);

  useEffect(() => {
    const el = markRef.current;
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "center" });
  }, [view]);

  if (gone !== null) {
    const copy = goneCopy(gone, scope);
    return (
      <p role="status" data-testid="source-gone">
        <strong>{copy.title}.</strong> {copy.text}
      </p>
    );
  }
  if (error) {
    return (
      <p className={styles.error} role="alert">
        The passage could not be loaded: {error}
      </p>
    );
  }
  if (!view) return <Spinner label="Loading passage" />;
  const imageUrl = personalSafeImageUrl(view.page_image_url, scope);
  // Lane s147-inlinepics (s147-small review L-1 .. L-3): see sourcePicture.
  const pic = sourcePicture(view, scope);
  const w = excerptWindow(view, null);
  const lang = languageName(view.language);
  return (
    <div className={styles.body}>
      <p className={styles.meta}>
        {view.doc_title}
        {view.page !== null ? ` · page ${view.page}` : ""}
        {lang ? ` · ${lang}` : ""}
      </p>
      {view.visual && imageUrl ? (
        <img
          className={styles.pageImage}
          src={imageUrl}
          alt={pic.imageIsCrop ? pic.alt : `${view.doc_title}, page ${view.page ?? ""}`}
        />
      ) : (
        <p
          className={styles.passage}
          lang={view.language || undefined}
          dir={dirFor(view.language, dirs)}
        >
          {w.pre}
          <mark ref={markRef} className={styles.mark}>
            {w.mark}
          </mark>
          {w.post}
        </p>
      )}
      {pic.description && pic.picture && (
        <img className={styles.pageImage} src={pic.picture} alt={pic.alt} loading="lazy" />
      )}
      {(pic.imageIsCrop && pic.image) || pic.description ? (
        <p className={styles.meta}>
          <a
            href={(pic.imageIsCrop && pic.image) || pic.picture || undefined}
            target="_blank"
            rel="noreferrer"
          >
            Open picture
          </a>
          {pic.render && (
            <>
              {" · "}
              <a href={pic.render} target="_blank" rel="noreferrer">
                Open full page
              </a>
            </>
          )}
        </p>
      ) : null}
    </div>
  );
}

function PagePassage({ target }: { target: Extract<SourcePassageTarget, { kind: "page" }> }) {
  const [page, setPage] = useState<PageMeta | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sources, setSources] = useState<PageSource[] | null>(null);
  const [sourcesNote, setSourcesNote] = useState<string | null>(null);
  const dirs = useContext(LanguageDirections);

  useEffect(() => {
    let cancelled = false;
    api<PageMeta>(`/pages/${encodeURIComponent(target.pageId)}`)
      .then((p) => !cancelled && setPage(p))
      .catch((e: unknown) => !cancelled && setError(e instanceof Error ? e.message : "failed"));
    return () => {
      cancelled = true;
    };
  }, [target.pageId]);

  const lead = pageLead(page?.markdown ?? null, 900);
  const markerKey = lead.markers.slice(0, 3).join("|");

  useEffect(() => {
    if (!markerKey) return;
    let cancelled = false;
    Promise.all(markerKey.split("|").map((m) => getPageSources(target.pageId, m)))
      .then((all) => {
        if (cancelled) return;
        const seen = new Set<string>();
        const rows: PageSource[] = [];
        for (const r of all) {
          for (const s of r.sources) {
            const id = s.claim_id ?? s.relation_id ?? "";
            if (seen.has(id)) continue;
            seen.add(id);
            rows.push(s);
          }
        }
        setSources(rows);
      })
      .catch(() => {
        if (!cancelled) setSourcesNote("The sources behind this page could not be listed here.");
      });
    return () => {
      cancelled = true;
    };
  }, [markerKey, target.pageId]);

  if (error) {
    return (
      <p className={styles.error} role="alert">
        The page could not be loaded: {error}
      </p>
    );
  }
  if (!page) return <Spinner label="Loading page" />;
  return (
    <div className={styles.body}>
      <p className={styles.meta}>
        Knowledge page{target.pageKind ? ` · ${target.pageKind}` : ""} ·{" "}
        <Link to={`/pages/${encodeURIComponent(target.pageId)}`}>Open page</Link>
      </p>
      {lead.text ? (
        <p className={styles.passage} dir="auto">
          {lead.text}
        </p>
      ) : (
        <p className={styles.meta}>This page has no summary paragraph.</p>
      )}
      {sources && sources.length > 0 && (
        <section className={styles.pageSources} aria-label="Sources behind this paragraph">
          <h3 className={styles.h3}>Sources behind this paragraph</h3>
          <ul>
            {sources.map((s) => (
              <li key={s.claim_id ?? s.relation_id}>
                <p className={styles.sourceTitle}>
                  <DocName name={s.doc_title} title={s.display_title} inline />
                  {s.page !== null ? ` · p. ${s.page}` : ""}
                  {s.advisory && (
                    <>
                      {" "}
                      <Badge tone="warn">advisory</Badge>
                    </>
                  )}
                </p>
                <blockquote
                  className={styles.quote}
                  lang={s.language ?? undefined}
                  dir={dirFor(s.language, dirs)}
                >
                  {s.excerpt}
                </blockquote>
              </li>
            ))}
          </ul>
        </section>
      )}
      {sourcesNote && <p className={styles.meta}>{sourcesNote}</p>}
    </div>
  );
}

export function SourcePassageModal({ target, onClose }: SourcePassageModalProps) {
  if (target === null) return null;
  // Portalled to <body>: the rail is a sticky (stacking-context) panel, and a modal rendered inside it would
  // sit under the docked composer.
  return createPortal(
    <Modal
      open={target !== null}
      onClose={onClose}
      size="lg"
      title={
        target.kind === "chunk" && target.displayTitle ? (
          <>
            [{target.citeId}] <DocName name={target.title} title={target.displayTitle} inline />
          </>
        ) : (
          `[${target.citeId}] ${target.title}`
        )
      }
    >
      {target?.kind === "chunk" && <ChunkPassage key={target.chunkId} target={target} />}
      {target?.kind === "page" && <PagePassage key={target.pageId} target={target} />}
    </Modal>,
    document.body,
  );
}
