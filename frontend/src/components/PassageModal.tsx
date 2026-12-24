// "Open passage": the existing GET /chunks/{id}/view route in a modal (no "Open document" until a document
// route exists — session 138 L-FIX, review M5).
// With a span, the cited span is highlighted (invariant 1: the exact raw span); without
// one, the whole chunk is shown plain (the nearest "document" view the API offers —
// there is no whole-document route).
import { useEffect, useState } from "react";

import { chunkView } from "../api/client";
import { personalSafeImageUrl } from "../api/scope";
import type { ChunkView } from "../api/types";
import { DocName } from "./DocName";
import { Modal } from "./ui/Modal";
import { Spinner } from "./ui/Spinner";
import { StatusLine } from "./ui/StatusLine";
import styles from "./PassageModal.module.css";
import { useScope } from "./scope/ScopeContext";
import { type GoneState, goneCopy, goneProbeDocId, goneState } from "./sourceGone";
import { sourcePicture } from "./sourcePicture";

export interface PassageTarget {
  chunkId: string;
  /** CANONICAL-frame span to highlight; omitted = the chunk plain. */
  span?: { start: number; end: number };
  title: string;
  /** R-147-197: the document's stored title (the heading, with the file name under it). */
  displayTitle?: string | null;
  /** The document the source names (W11-DEL D-04: sent with the request in the team corpus only). */
  docId?: string | null;
}

function Excerpt({ view, highlight }: { view: ChunkView; highlight: boolean }) {
  // Offsets are excerpt-relative code points (see CitationRail.Excerpt); slice the
  // code-point array so astral characters do not shift the highlight.
  const cps = Array.from(view.text);
  const start = Math.max(0, Math.min(view.char_start, cps.length));
  const end = Math.max(start, Math.min(view.char_end, cps.length));
  if (!highlight || end <= start) return <p className={styles.excerpt}>{view.text}</p>;
  return (
    <p className={styles.excerpt}>
      {cps.slice(0, start).join("")}
      <mark>{cps.slice(start, end).join("")}</mark>
      {cps.slice(end).join("")}
    </p>
  );
}

export function PassageModal({
  target,
  onClose,
}: {
  target: PassageTarget | null;
  onClose: () => void;
}) {
  const [view, setView] = useState<ChunkView | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [gone, setGone] = useState<GoneState | null>(null);
  const { scope } = useScope();
  const chunkId = target?.chunkId ?? null;
  const spanStart = target?.span?.start;
  const spanEnd = target?.span?.end;
  const docId = goneProbeDocId(target?.docId, scope);

  useEffect(() => {
    setView(null);
    setError(null);
    setGone(null);
    if (chunkId === null) return;
    let cancelled = false;
    const span =
      spanStart !== undefined && spanEnd !== undefined
        ? { start: spanStart, end: spanEnd }
        : undefined;
    (docId !== undefined ? chunkView(chunkId, span, { docId }) : chunkView(chunkId, span))
      .then((v) => {
        if (!cancelled) setView(v);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        // PUS-P5-X2: a source no longer in his store (deleted, or replaced by a re-index or a re-sync); W11-DEL DEL-7
        // (D-04): a passage that left the shared store (removed, or updated in place).
        const g = goneState(e, scope);
        if (g !== null) setGone(g);
        else setError(e instanceof Error ? e.message : String(e));
      });
    return () => {
      cancelled = true;
    };
  }, [chunkId, spanStart, spanEnd, docId, scope]);
  const imageUrl = personalSafeImageUrl(view?.page_image_url, scope);
  // Lane s147-inlinepics (s147-small review L-1 .. L-3): a crop is named as a picture, a picture DESCRIPTION shows
  // its picture, and the full-page render is offered beside a crop.
  const pic = sourcePicture(view, scope);

  return (
    <Modal
      open={target !== null}
      onClose={onClose}
      title={<DocName name={target?.title ?? "Passage"} title={target?.displayTitle} />}
      size="lg"
    >
      {gone !== null && (
        <StatusLine tone="info">
          {goneCopy(gone, scope).title}. {goneCopy(gone, scope).text}
        </StatusLine>
      )}
      {error && <StatusLine tone="error">Could not load the passage: {error}</StatusLine>}
      {!error && gone === null && !view && <Spinner label="Loading passage" />}
      {view && (
        <div className={styles.body}>
          <p className={styles.meta}>
            {view.doc_title}
            {view.page !== null ? ` · p.${view.page}` : ""}
            {view.language ? ` · ${view.language}` : ""}
          </p>
          {view.visual && imageUrl && (
            <img
              className={styles.pageImage}
              src={imageUrl}
              alt={pic.imageIsCrop ? pic.alt : "Source page"}
            />
          )}
          {pic.description && pic.picture && (
            <img className={styles.pageImage} src={pic.picture} alt={pic.alt} loading="lazy" />
          )}
          <Excerpt view={view} highlight={spanStart !== undefined} />
          {pic.render && (
            <a className={styles.meta} href={pic.render} target="_blank" rel="noreferrer">
              Open full page
            </a>
          )}
        </div>
      )}
    </Modal>
  );
}
