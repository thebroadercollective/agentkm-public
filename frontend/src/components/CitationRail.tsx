// Sources rail (session 138 lane L-A; rebuilt from the Wave 6a citation rail). One entry per DELIVERED
// citation, in delivered numbering: title, type / language / page, and the cited span highlighted inside its
// excerpt (GET /chunks/{id}/view — the provenance viewer, invariant 1: a persisted span, never a guess). The
// component takes a LIST so OI-789 conversations can feed it conversation-global numbering later (m-5).
//
// The link to the prose is the product's one memorable interaction: selecting a mark lights its entry,
// scrolls it into view and replays a short highlight on its span; hovering an entry reports the cite so the
// prose emphasises that source's marks.
//
// Session 112 lane L-FE (OI-509): a CLAIM-ROW cite resolves through the SAME route as a chunk cite — its
// `ref_id` is the chunk holding the claim — with the claim's canonical span as `span_start`/`span_end`, so the
// highlight is the claim's exact raw span, not the whole chunk. Any citation the rail cannot resolve (an
// unknown kind, a claim row without a span) stays listed and says "unrenderable citation" — never a crash,
// never a silent drop.
//
// Session 138 lane L-FIX (frontend review M4 / M1): with `citedIds` the rail separates what the answer CITES
// ("Cited", first, delivered numbering kept) from the rest of the delivered context ("Also in context",
// collapsed; its excerpts load only when opened; an uncited entry has no "show in the answer" jump). Keyboard:
// one tab stop per entry (its title); Up/Down/Home/End move between entries; an entry's own actions join the tab
// order once it is selected — never a 100-stop trap between the answer and the composer.
import {
  type KeyboardEvent as ReactKeyboardEvent,
  useContext,
  useEffect,
  useRef,
  useState,
} from "react";
import { Link } from "react-router-dom";

import { api, chunkView } from "../api/client";
import { personalSafeImageUrl } from "../api/scope";
import type { ChunkView, Citation, CitationClaimRow } from "../api/types";
import type { PageMeta } from "../pages/PageView";
import { LanguageDirections, dirFor } from "./bidi";
import styles from "./CitationRail.module.css";
import { docNameText } from "./DocName";
import { useScope } from "./scope/ScopeContext";
import { type GoneState, goneCopy, goneProbeDocId, goneState } from "./sourceGone";
import { SourcePassageModal, type SourcePassageTarget } from "./SourcePassageModal";
import { sourcePicture } from "./sourcePicture";
import { excerptWindow, languageName, pageLead, sourceTypeLabel } from "./sourceText";
import { Badge, Icon } from "./ui";

export interface CitationRailProps {
  citations: Citation[];
  /** The selected cite (its entry is lit). */
  activeCiteId: number | null;
  /** Increments on every selection, so re-selecting the same cite still scrolls and replays the highlight. */
  activation?: number;
  /** The cite whose marks are hovered in the prose (its entry is tinted). */
  hoverCiteId?: number | null;
  onSelect: (citeId: number) => void;
  /** Hovering / focusing an entry (null on leave). */
  onHover?: (citeId: number | null) => void;
  /** The entry's number: jump to the cite's first mark in the answer. */
  onJumpToText?: (citeId: number) => void;
  /** The cite ids the answer text marks (review M4). Given, entries split into "Cited" and a collapsed "Also in
   * context"; absent, one flat list (every entry treated as cited). */
  citedIds?: ReadonlySet<number> | null;
}

/** How one citation resolves — the single classification every renderer reads. */
export type Resolved =
  | { variant: "point"; chunkId: string; title: string }
  | { variant: "chunk"; chunkId: string; title: string }
  | { variant: "page"; pageId: string; title: string; pageKind: string | null }
  | {
      variant: "claim";
      chunkId: string;
      span: { start: number; end: number };
      title: string;
      cite: CitationClaimRow;
    }
  | { variant: "unrenderable"; kind: string; reason: string };

const isStr = (v: unknown): v is string => typeof v === "string" && v.length > 0;
const isInt = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v);

/** Classify on the wire's runtime shape, not on the static union: the server may ship a
 * kind this client does not know, or a claim row missing the fields it resolves by. */
export function resolveCite(c: Citation): Resolved {
  if (!("kind" in c)) return { variant: "point", chunkId: c.chunk_id, title: c.doc_title };
  const kind: unknown = (c as { kind: unknown }).kind;
  switch (kind) {
    case "page":
      return { variant: "page", pageId: c.ref_id, title: c.title, pageKind: c.page_kind };
    case "chunk":
      return { variant: "chunk", chunkId: c.ref_id, title: c.title };
    case "claim_row": {
      const row = c as CitationClaimRow;
      if (
        isStr(row.ref_id) &&
        isStr(row.claim_id) &&
        isInt(row.char_start) &&
        isInt(row.char_end) &&
        row.char_start < row.char_end
      ) {
        return {
          variant: "claim",
          chunkId: row.ref_id,
          span: { start: row.char_start, end: row.char_end },
          title: isStr(row.title) ? row.title : "untitled document",
          cite: row,
        };
      }
      return {
        variant: "unrenderable",
        kind: "claim_row",
        reason: "a claim row without a resolvable source span",
      };
    }
    default:
      return {
        variant: "unrenderable",
        kind: String(kind),
        reason: `citation kind "${String(kind)}", which this client cannot resolve to a source span`,
      };
  }
}

/** The name a cite was delivered with (the rail, the copied conversation; `citeName` for a mark). */
export function citeTitle(c: Citation): string {
  const r = resolveCite(c);
  if (r.variant === "unrenderable") return `unrenderable citation (${r.kind})`;
  if (r.variant === "claim") return `${claimFact(r.cite)} — ${r.title}`;
  return r.title;
}

/** A mark's accessible name: the document's title first when there is one. `citeTitle` itself never carries it: the
 * copied conversation's Sources list keeps the names the answer was delivered with. */
export function citeName(c: Citation): string {
  return "display_title" in c && c.display_title
    ? docNameText(citeTitle(c), c.display_title)
    : citeTitle(c);
}

/** The row's fact — `entity · attribute = value` when the server ships it, else the claim id. */
function claimFact(row: CitationClaimRow): string {
  if (isStr(row.entity) && isStr(row.attribute) && isStr(row.value)) {
    return `${row.entity} · ${row.attribute} = ${row.value}`;
  }
  return `claim ${row.claim_id}`;
}

/** The chunk to resolve via `/chunks/{id}/view` (plus the claim span for a claim row), or null — a page
 * cite's `page_id` is NOT a `chunk_id`, and an unrenderable cite has nothing this client may fetch. */
function fetchTarget(
  r: Resolved,
): { chunkId: string; span?: { start: number; end: number } } | null {
  if (r.variant === "claim") return { chunkId: r.chunkId, span: r.span };
  if (r.variant === "point" || r.variant === "chunk") return { chunkId: r.chunkId };
  return null;
}

/** The document a cite names (W11-DEL D-04): a point cite's and a claim row's `doc_id`; a synthesis chunk cite carries
 * none on the wire (km.retrieval.citations.cite_payload), so its gone state stays "removed or updated". */
function citeDocId(c: Citation, r: Resolved): string | null {
  if (r.variant === "claim") return r.cite.doc_id ?? null;
  if (r.variant === "point" && "doc_id" in c && typeof c.doc_id === "string") return c.doc_id;
  return null;
}

function typeLine(c: Citation, r: Resolved, view: ChunkView | null): string {
  const parts: string[] = [];
  if (r.variant === "page") {
    parts.push(r.pageKind ? `Knowledge page · ${r.pageKind}` : "Knowledge page");
  } else if (r.variant === "claim") {
    parts.push("Fact");
  } else if (r.variant === "unrenderable") {
    parts.push("Unknown source");
  } else {
    parts.push(sourceTypeLabel("kind" in c ? c.source_type : null));
  }
  const lang = languageName(("language" in c ? c.language : null) ?? view?.language ?? null);
  if (lang) parts.push(lang);
  const page = typeof c.page === "number" ? c.page : (view?.page ?? null);
  if (typeof page === "number") parts.push(`p. ${page}`);
  return parts.join(" · ");
}

interface EntryProps {
  cite: Citation;
  /** The answer text marks this cite (false: no jump to the text — there is nothing to jump to). */
  cited: boolean;
  active: boolean;
  activation: number;
  hovered: boolean;
  onSelect: (n: number) => void;
  onHover?: (n: number | null) => void;
  onJumpToText?: (n: number) => void;
  onOpen: (t: SourcePassageTarget) => void;
}

function SourceEntry({
  cite,
  cited,
  active,
  activation,
  hovered,
  onSelect,
  onHover,
  onJumpToText,
  onOpen,
}: EntryProps) {
  const r = resolveCite(cite);
  const target = fetchTarget(r);
  const chunkId = target?.chunkId ?? null;
  const spanStart = target?.span?.start ?? null;
  const spanEnd = target?.span?.end ?? null;
  const citedDoc = citeDocId(cite, r);
  const pageId = r.variant === "page" ? r.pageId : null;
  const [view, setView] = useState<ChunkView | null>(null);
  // The delivery (the citation object) the view was asked for: a newer delivery's title, or none, replaces the view's.
  const [viewOf, setViewOf] = useState<Citation | null>(null);
  const [lead, setLead] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [imageFailed, setImageFailed] = useState(false);
  const [pictureFailed, setPictureFailed] = useState(false);
  // PUS-P5-X2: a cited source no longer in his store (scope `mine`, the chunk view is a 404): deleted, or replaced.
  // W11-DEL DEL-7 (D-04): in the team corpus too, a passage that left the store (removed, or updated in place).
  const [gone, setGone] = useState<GoneState | null>(null);
  const ref = useRef<HTMLLIElement | null>(null);
  const dirs = useContext(LanguageDirections);
  const { scope } = useScope();

  useEffect(() => {
    setView(null);
    setError(null);
    setGone(null);
    if (chunkId === null) return;
    let cancelled = false;
    // A chunk cite's request stays the one-argument call (its wire request is unchanged). W11-DEL D-04: in the team
    // corpus a cite that names its document sends it (`?doc_id=`), so a gone passage says removed or updated.
    // Promise.resolve: tolerate a stubbed client that returns nothing.
    const docId = goneProbeDocId(citedDoc, scope);
    const span = spanStart !== null && spanEnd !== null ? { start: spanStart, end: spanEnd } : null;
    const req = Promise.resolve(
      docId !== undefined
        ? chunkView(chunkId, span ?? undefined, { docId })
        : span !== null
          ? chunkView(chunkId, span)
          : chunkView(chunkId),
    );
    req
      .then((v) => {
        if (cancelled) return;
        setView(v ?? null);
        setViewOf(cite);
      })
      .catch((e: unknown) => {
        if (cancelled) return;
        const g = goneState(e, scope);
        if (g !== null) setGone(g);
        else setError(e instanceof Error ? e.message : "failed to load the passage");
      });
    return () => {
      cancelled = true;
    };
    // `cite` is not a dependency: a new delivery of the same passage does not read it again (`viewOf`).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chunkId, spanStart, spanEnd, citedDoc, scope]);
  // C-C 3.1: in scope `mine` a page image comes only from /me/store/pages/ (an image element sends no scope header).
  const imageUrl = personalSafeImageUrl(view?.page_image_url, scope);
  // Lane s147-inlinepics (s147-small review L-1 .. L-3): the cited picture's own crop — for a picture DESCRIPTION too
  // — and the full-page render beside it; `imageIsCrop` says whether the visual image IS the crop (the wording).
  const pic = sourcePicture(view, scope);

  useEffect(() => {
    setLead(null);
    if (pageId === null) return;
    let cancelled = false;
    Promise.resolve(api<PageMeta>(`/pages/${encodeURIComponent(pageId)}`))
      .then((p) => !cancelled && setLead(pageLead(p?.markdown ?? null).text))
      .catch(() => !cancelled && setLead(""));
    return () => {
      cancelled = true;
    };
  }, [pageId]);

  useEffect(() => {
    if (!active) return;
    const el = ref.current;
    if (!el) return;
    const reduce =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const behavior: ScrollBehavior = reduce ? "auto" : "smooth";
    // Scroll ONLY the rail's own scroller (never the page) when it scrolls; otherwise (sources stacked
    // under the answer on narrow screens) bring the entry into view in the page.
    const scroller = el.closest<HTMLElement>("[data-rail-scroll]");
    if (scroller && scroller.scrollHeight > scroller.clientHeight + 1) {
      const er = el.getBoundingClientRect();
      const sr = scroller.getBoundingClientRect();
      if (er.top < sr.top || er.bottom > sr.bottom) {
        const delta =
          er.top < sr.top || er.height > sr.height
            ? er.top - sr.top - 8
            : er.bottom - sr.bottom + 8;
        if (typeof scroller.scrollBy === "function") scroller.scrollBy({ top: delta, behavior });
        else scroller.scrollTop += delta;
      }
      return;
    }
    if (typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "nearest", behavior });
  }, [active, activation]);

  const n = cite.cite_id;
  const title =
    r.variant === "unrenderable"
      ? `Unrenderable citation (${r.kind})`
      : (view?.doc_title ?? r.title);
  // R-147-197: the document's stored title, the file name under it, as the newest of the two reads has it (the passage
  // view, or a delivery after it): "none" counts too. None for a source that left the store.
  const newest = view !== null && viewOf === cite ? view : cite;
  const docTitle = gone !== null ? null : (newest.display_title ?? null);
  const cls = [
    styles.entry,
    active ? styles.active : "",
    hovered ? styles.hovered : "",
    r.variant === "unrenderable" ? styles.unrenderable : "",
    cited ? "" : styles.uncited,
  ]
    .filter(Boolean)
    .join(" ");

  // Review M1: the title is the entry's one tab stop; its other controls are tabbable only while it is selected.
  const inner = active ? 0 : -1;

  const open = () => {
    if (r.variant === "page") {
      onOpen({ kind: "page", citeId: n, pageId: r.pageId, title: r.title, pageKind: r.pageKind });
    } else if (target) {
      onOpen({
        kind: "chunk",
        citeId: n,
        chunkId: target.chunkId,
        span: target.span,
        title,
        displayTitle: docTitle,
        view,
        docId: citedDoc,
      });
    }
  };

  let excerpt: JSX.Element | null = null;
  if (r.variant === "unrenderable") {
    excerpt = (
      <p className={styles.note} role="status" aria-label="Unrenderable citation">
        [{n}] is {r.reason}. Its source is not shown here.
      </p>
    );
  } else if (r.variant === "page") {
    excerpt =
      lead === null ? (
        <p className={styles.skeleton} aria-hidden="true" />
      ) : lead ? (
        <p className={styles.excerpt}>{lead}</p>
      ) : null;
  } else if (gone !== null) {
    const copy = goneCopy(gone, scope);
    excerpt = (
      <p className={styles.note} role="status" data-testid="source-gone">
        <strong>{copy.title}.</strong> {copy.text}
      </p>
    );
  } else if (error) {
    excerpt = (
      <p className={styles.error} role="alert">
        The passage could not be loaded: {error}
      </p>
    );
  } else if (!view) {
    excerpt = <p className={styles.skeleton} aria-label="Loading passage" />;
  } else if (view.visual && imageUrl && !imageFailed) {
    excerpt = (
      <button type="button" className={styles.thumbButton} onClick={open} tabIndex={inner}>
        <img
          className={styles.thumb}
          src={imageUrl}
          // Review L-2: the image may be the figure's own crop, not the page.
          alt={pic.imageIsCrop ? pic.alt : `${view.doc_title}, page ${view.page ?? ""}`}
          onError={() => setImageFailed(true)}
        />
      </button>
    );
  } else {
    const w = excerptWindow(view);
    excerpt = (
      <>
        <p
          className={styles.excerpt}
          lang={view.language || undefined}
          dir={dirFor(view.language, dirs)}
        >
          {w.preCut && "…"}
          {w.pre}
          {w.mark && (
            <mark key={active ? `a-${activation}` : "idle"} className={styles.span}>
              {w.mark}
              {w.markCut && "…"}
            </mark>
          )}
          {w.post}
          {w.postCut && !w.markCut && "…"}
        </p>
        {/* Review L-1: a cited picture DESCRIPTION shows the picture it describes, under its highlighted text. */}
        {pic.description && pic.picture && !pictureFailed && (
          <button type="button" className={styles.thumbButton} onClick={open} tabIndex={inner}>
            <img
              className={styles.thumb}
              src={pic.picture}
              alt={pic.alt}
              loading="lazy"
              onError={() => setPictureFailed(true)}
            />
          </button>
        )}
      </>
    );
  }

  return (
    <li
      ref={ref}
      id={`source-${n}`}
      className={cls}
      onMouseEnter={() => onHover?.(n)}
      onMouseLeave={() => onHover?.(null)}
    >
      <div className={styles.head}>
        {cited ? (
          <button
            type="button"
            className={styles.num}
            onClick={() => (onJumpToText ? onJumpToText(n) : onSelect(n))}
            aria-label={`Show source ${n} in the answer`}
            title="Show in the answer"
            tabIndex={inner}
          >
            {n}
          </button>
        ) : (
          <span className={[styles.num, styles.numStatic].join(" ")} aria-hidden="true">
            {n}
          </span>
        )}
        <button
          type="button"
          className={styles.titleButton}
          data-rail-entry=""
          aria-pressed={active}
          onClick={() => onSelect(n)}
          onFocus={() => onHover?.(n)}
          onBlur={() => onHover?.(null)}
        >
          {!cited && <span className="visually-hidden">Not cited in the answer: </span>}
          <span className={styles.title} dir="auto" title={docTitle ?? undefined}>
            {docTitle ?? title}
          </span>
          {docTitle !== null && (
            <span className={styles.file} dir="auto">
              {title}
            </span>
          )}
          <span className={styles.meta}>{typeLine(cite, r, view)}</span>
        </button>
      </div>
      {r.variant === "claim" && (
        <div className={styles.claim} aria-label="Claim row">
          <p className={styles.fact}>
            {claimFact(r.cite)}
            {r.cite.advisory === true && (
              <>
                {" "}
                <Badge tone="warn">advisory</Badge>
              </>
            )}
          </p>
          <p className={styles.meta}>
            claim {r.cite.claim_id}
            {isInt(r.cite.supporting_documents)
              ? ` · ${r.cite.supporting_documents} supporting document${
                  r.cite.supporting_documents === 1 ? "" : "s"
                }`
              : ""}
            {` · characters ${r.span.start}–${r.span.end} of the source text`}
          </p>
        </div>
      )}
      {excerpt}
      {r.variant !== "unrenderable" && (
        <div className={styles.actions}>
          {r.variant === "page" ? (
            <>
              <button type="button" className={styles.action} onClick={open} tabIndex={inner}>
                Page sources
              </button>
              <Link
                className={styles.action}
                to={`/pages/${encodeURIComponent(r.pageId)}`}
                tabIndex={inner}
              >
                Open page
                <Icon name="external" size={14} />
              </Link>
            </>
          ) : gone !== null ? null : (
            <>
              <button type="button" className={styles.action} onClick={open} tabIndex={inner}>
                Open passage
              </button>
              {pic.image && (
                <a
                  tabIndex={inner}
                  className={styles.action}
                  href={pic.image}
                  target="_blank"
                  rel="noreferrer"
                >
                  {/* Review L-2: the link names what it opens. */}
                  {pic.imageIsCrop ? "Open picture" : "Open page image"}
                  <Icon name="external" size={14} />
                </a>
              )}
              {pic.description && pic.picture && (
                <a
                  tabIndex={inner}
                  className={styles.action}
                  href={pic.picture}
                  target="_blank"
                  rel="noreferrer"
                >
                  Open picture
                  <Icon name="external" size={14} />
                </a>
              )}
              {/* Review L-3: where a crop is shown, the full-page render too (only an OCR'd page has one). */}
              {pic.render && (
                <a
                  tabIndex={inner}
                  className={styles.action}
                  href={pic.render}
                  target="_blank"
                  rel="noreferrer"
                >
                  Open full page
                  <Icon name="external" size={14} />
                </a>
              )}
            </>
          )}
        </div>
      )}
    </li>
  );
}

/** Up/Down/Home/End between the entries' title buttons (one tab stop per entry, review M1). */
function onListKey(e: ReactKeyboardEvent<HTMLElement>) {
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
  const target = e.target as HTMLElement;
  if (!target.hasAttribute("data-rail-entry")) return;
  const root = e.currentTarget;
  const items = Array.from(root.querySelectorAll<HTMLElement>("[data-rail-entry]"));
  const i = items.indexOf(target);
  if (i === -1) return;
  const next =
    e.key === "Home"
      ? 0
      : e.key === "End"
        ? items.length - 1
        : Math.min(items.length - 1, Math.max(0, i + (e.key === "ArrowDown" ? 1 : -1)));
  e.preventDefault();
  items[next]?.focus();
}

export function CitationRail({
  citations,
  activeCiteId,
  activation = 0,
  hoverCiteId = null,
  onSelect,
  onHover,
  onJumpToText,
  citedIds = null,
}: CitationRailProps) {
  const [passage, setPassage] = useState<SourcePassageTarget | null>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  const cited = citedIds ? citations.filter((c) => citedIds.has(c.cite_id)) : citations;
  const uncited = citedIds ? citations.filter((c) => !citedIds.has(c.cite_id)) : [];
  // Grouping only when the answer marks at least one source: otherwise one flat list (nothing to separate).
  const grouped = citedIds !== null && cited.length > 0 && uncited.length > 0;
  const activeUncited = uncited.some((c) => c.cite_id === activeCiteId);
  useEffect(() => {
    if (activeUncited) setMoreOpen(true);
  }, [activeUncited, activation]);
  if (citations.length === 0) return null;

  const entry = (c: Citation, isCited: boolean) => (
    <SourceEntry
      key={c.cite_id}
      cite={c}
      cited={isCited}
      active={c.cite_id === activeCiteId}
      activation={activation}
      hovered={c.cite_id === hoverCiteId}
      onSelect={onSelect}
      onHover={onHover}
      onJumpToText={onJumpToText}
      onOpen={setPassage}
    />
  );

  return (
    <div onKeyDown={onListKey}>
      {!grouped ? (
        <ol className={styles.list} aria-label="Sources">
          {citations.map((c) => entry(c, citedIds === null || citedIds.has(c.cite_id)))}
        </ol>
      ) : (
        <>
          <h3 className={styles.groupHead} id="rail-cited">
            Cited <span className={styles.groupCount}>{cited.length}</span>
          </h3>
          <ol className={styles.list} aria-labelledby="rail-cited">
            {cited.map((c) => entry(c, true))}
          </ol>
          <button
            type="button"
            className={styles.groupToggle}
            aria-expanded={moreOpen}
            aria-controls="rail-context"
            onClick={() => setMoreOpen((o) => !o)}
          >
            <Icon name={moreOpen ? "chevron-down" : "chevron-right"} size={14} />
            Also in context <span className={styles.groupCount}>{uncited.length}</span>
          </button>
          {moreOpen && (
            // Mounted only when opened: the collapsed group's excerpts are never fetched up front (M4).
            <ol id="rail-context" className={styles.list} aria-label="Also in context">
              {uncited.map((c) => entry(c, false))}
            </ol>
          )}
          {!moreOpen && (
            <p className={styles.groupNote}>Passages the answer was given but does not cite.</p>
          )}
        </>
      )}
      <SourcePassageModal target={passage} onClose={() => setPassage(null)} />
    </div>
  );
}
