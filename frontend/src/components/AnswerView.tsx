// Wave 6a Task A1a extracted the plain-markdown renderer into
// ../components/Markdown.tsx (adding GFM table support there). Task A7 wires
// this component's other job: the composer's mechanical FR-R5/OI-27a tension
// callout is plain markdown text — a "> ⚖ **Conflicting sources:** …"
// blockquote whose structural coverage `tension_coverage_check` already
// guarantees server-side (src/km/retrieval/post_checks.py). AnswerView
// splits that exact block shape out of the answer markdown and renders it as
// a styled <TensionCallout> instead of raw blockquote text; everything else
// still flows through the shared <Markdown> renderer unchanged.
//
// Session 138 lane L-A: the answer is set as reading prose and every [n] becomes a numbered source mark
// (click = select the source, hover = light its rail entry). There is no draft mode any more (OI-777: the
// page never renders draft text).
//
// Lane s147-inlinepics (owner R-147-23 option (B)): a cited picture also shows INLINE, under the sentence that cites
// it (the sources rail keeps its own). The server names the pictures (`pictures`, one per cited citation whose chunk
// points at a picture); this view places each under the first sentence that marks its citation, once per answer
// (a picture two citations share — a visual chunk and its description — shows once). A picture is only ever shown
// for a citation the text marks and the delivered list holds (INV.01): an uncited source never shows one.
import type { ReactNode } from "react";

import type { AnswerPicture, Citation } from "../api/types";
import { markedCiteIds } from "../views/ask/answerText";
import styles from "./AnswerView.module.css";
import { CITE_NUM, citeNumber, useDir } from "./bidi";
import { CitedPicture } from "./CitedPicture";
import { type AfterCiteItem, Markdown } from "./Markdown";
import { TensionCallout, type TensionCalloutPole } from "./TensionCallout";

export interface AnswerViewProps {
  /** The answer BODY to render (the Ask page splits the coverage line off first). */
  markdown: string;
  /** Delivered citations, or null when they cannot be reconstructed (an older answer): every [n] then renders
   * as a plain, non-interactive mark so the reader still sees where the sourcing was. */
  citations: Citation[] | null;
  onCiteClick?: (citeId: number) => void;
  /** Hovering / focusing a mark (null on leave) — the sources rail lights its entry. */
  onCiteHover?: (citeId: number | null) => void;
  /** The cite the reader selected (its marks render filled). */
  activeCiteId?: number | null;
  /** The cite hovered in the sources rail (its marks are emphasised, the others recede). */
  hoverCiteId?: number | null;
  /** OI-786: display-only — marks are hidden, never removed; the sources stay reachable. */
  hideCitations?: boolean;
  /** Accessible-name detail for a mark (the source title). */
  citeLabel?: (citeId: number) => string | undefined;
  /** Opens the sources behind a tension pole's claim (review m9); absent = the pole marks are inert. */
  onClaimSources?: (claimId: string) => void;
  /** The answer's language (read off the delivered text). Sets `lang` and `dir` on the answer root
   * (Farsi DESIGN §2.10 item 1); the direction comes from GET /ask/languages, "auto" when unknown. */
  language?: string | null;
  /** R-147-23: the cited pictures the server named for this answer (absent / empty = none). */
  pictures?: readonly AnswerPicture[] | null;
}

/** The document title of a delivered citation (a picture's caption / alt when its figure has no label). */
function sourceTitle(c: Citation | undefined): string | null {
  if (!c) return null;
  const t =
    "kind" in c ? (c as { title?: unknown }).title : (c as { doc_title?: unknown }).doc_title;
  return typeof t === "string" && t !== "" ? t : null;
}

/**
 * The cited-pictures hook for <Markdown afterCites>: the pictures of the given marks, each keyed by its URL (so a
 * picture two citations share is placed once). Only a picture whose citation is DELIVERED is ever returned; `skip`
 * holds the URLs an earlier segment of this answer already placed; `hideNumbers` ("Hide citations") keeps every
 * picture and drops its number badge (D-1856, review L-5). Exported for direct unit testing.
 */
export function pictureItems(
  pictures: readonly AnswerPicture[] | null | undefined,
  citations: readonly Citation[] | null,
  skip: ReadonlySet<string> = new Set(),
  hideNumbers = false,
): ((ids: readonly number[]) => AfterCiteItem[]) | undefined {
  if (!pictures || pictures.length === 0 || !citations || citations.length === 0) return undefined;
  const byCite = new Map(citations.map((c) => [c.cite_id, c]));
  const byId = new Map<number, AnswerPicture[]>();
  for (const p of pictures) {
    if (!byCite.has(p.cite_id) || typeof p.url !== "string" || p.url === "") continue;
    byId.set(p.cite_id, [...(byId.get(p.cite_id) ?? []), p]);
  }
  if (byId.size === 0) return undefined;
  return (ids) => {
    const out: AfterCiteItem[] = [];
    const seen = new Set<string>();
    for (const n of ids) {
      for (const p of byId.get(n) ?? []) {
        if (skip.has(p.url) || seen.has(p.url)) continue;
        seen.add(p.url);
        out.push({
          key: p.url,
          node: (
            <CitedPicture
              picture={p}
              sourceTitle={sourceTitle(byCite.get(n))}
              displayTitle={byCite.get(n)?.display_title}
              hideNumber={hideNumbers}
            />
          ),
        });
      }
    }
    return out;
  };
}

type AnswerSegment =
  | { kind: "markdown"; markdown: string }
  | { kind: "tension"; subject: string; poles: TensionCalloutPole[] };

// Mirrors src/km/retrieval/post_checks.py EXACTLY: TENSION_CALLOUT_PREFIX
// ("> ⚖ **Conflicting sources:**") + _render_callout/_render_pole_bullet's
// two bullet shapes (rich, when synth_select resolved a PoleView; bare
// "> - [[claim:<id>]]" otherwise). Keep in sync if the backend format moves.
const HEAD_RE = /^>\s*⚖\s*\*\*Conflicting sources:\*\*\s*(.*)$/;
const RICH_BULLET_RE =
  /^>\s*-\s+\*\*(.+?)\*\*\s+—\s+(.+?),\s+authority tier\s+(\d+)(?:,\s+(.+?))?\s+\[\[claim:([^\]]+)\]\]\s*$/;
const BARE_BULLET_RE = /^>\s*-\s+\[\[claim:([^\]]+)\]\]\s*$/;

function parseTensionBlock(
  lines: string[],
): { subject: string; poles: TensionCalloutPole[] } | null {
  const head = HEAD_RE.exec(lines[0] ?? "");
  if (!head) return null;
  const poles: TensionCalloutPole[] = [];
  for (const line of lines.slice(1)) {
    const rich = RICH_BULLET_RE.exec(line);
    if (rich) {
      poles.push({
        claim_id: rich[5],
        value: rich[1],
        source_title: rich[2],
        authority_tier: Number(rich[3]),
        date: rich[4]?.trim() ?? null,
      });
      continue;
    }
    const bare = BARE_BULLET_RE.exec(line);
    if (bare) {
      poles.push({ claim_id: bare[1] });
      continue;
    }
    // A blockquote line that starts like a callout but has an unrecognized
    // pole shape: bail out to plain markdown rather than risk silently
    // dropping content (provenance is sacred — never guess at a marker).
    return null;
  }
  if (poles.length === 0) return null;
  return { subject: head[1].trim(), poles };
}

/**
 * Splits answer markdown into alternating prose and tension-callout
 * segments, preserving original order. A run of consecutive `>` lines is a
 * tension block only if it matches the exact mechanical shape above;
 * anything else (including a non-callout blockquote) stays plain markdown,
 * unchanged from pre-A7 behavior. Exported for direct unit testing.
 */
export function splitAnswerSegments(markdown: string): AnswerSegment[] {
  const lines = markdown.split("\n");
  const segments: AnswerSegment[] = [];
  let mdBuf: string[] = [];
  let quoteBuf: string[] = [];

  const flushMd = () => {
    if (mdBuf.length > 0) {
      segments.push({ kind: "markdown", markdown: mdBuf.join("\n") });
      mdBuf = [];
    }
  };
  const flushQuote = () => {
    if (quoteBuf.length === 0) return;
    const parsed = parseTensionBlock(quoteBuf);
    if (parsed) {
      flushMd();
      segments.push({ kind: "tension", subject: parsed.subject, poles: parsed.poles });
    } else {
      mdBuf.push(...quoteBuf);
    }
    quoteBuf = [];
  };

  for (const line of lines) {
    if (line.trimStart().startsWith(">")) {
      quoteBuf.push(line);
    } else {
      flushQuote();
      mdBuf.push(line);
    }
  }
  flushQuote();
  flushMd();
  return segments;
}

/** Display-only spacing: drop the blank before a [n] mark ("States [15]." renders without a gap before the
 * full stop) so a superscript mark, or a hidden one, never leaves a hole before punctuation. Code is left
 * untouched. The delivered text itself is never changed (copy and provenance read the original). */
/** A blank before a [n] mark (Persian / Arabic-Indic digits accepted, Farsi DESIGN §2.10 item 4). */
const TIGHTEN = new RegExp(`(\\S)[ \\t]+(?=\\[(${CITE_NUM})\\])`, "g");

export function tightenMarks(markdown: string, known: ReadonlySet<number> | null = null): string {
  // Session 138 lane L-FIX: only a ref that RENDERS as a mark is tightened ("In [2024]" keeps its space when 2024
  // is not a delivered cite); `known` null = every [n] renders (an older answer's plain marks).
  const tighten = (m: string, pre: string, n: string) =>
    known === null || known.has(citeNumber(n)) ? pre : m;
  let inFence = false;
  return markdown
    .split("\n")
    .map((line) => {
      if (/^\s*```/.test(line)) {
        inFence = !inFence;
        return line;
      }
      if (inFence) return line;
      return line
        .split("`")
        .map((seg, i) => (i % 2 === 1 ? seg : seg.replace(TIGHTEN, tighten)))
        .join("`");
    })
    .join("\n");
}

export function AnswerView({
  markdown,
  citations,
  onCiteClick,
  onCiteHover,
  activeCiteId = null,
  hoverCiteId = null,
  hideCitations = false,
  citeLabel,
  onClaimSources,
  language = null,
  pictures = null,
}: AnswerViewProps) {
  const dir = useDir(language);
  const known = citations === null ? null : new Set(citations.map((c) => c.cite_id));
  const segments = splitAnswerSegments(tightenMarks(markdown, known));
  // R-147-23: each markdown segment places the pictures of its own marks; a picture an EARLIER segment's marks
  // already placed is skipped (a tension callout splits the answer into several segments).
  const segmentAfter = new Map<number, ReturnType<typeof pictureItems>>();
  if (pictures && pictures.length > 0 && citations !== null) {
    const placedBefore = new Set<string>();
    segments.forEach((seg, i) => {
      if (seg.kind !== "markdown") return;
      segmentAfter.set(i, pictureItems(pictures, citations, new Set(placedBefore), hideCitations));
      const marked = markedCiteIds(seg.markdown);
      for (const p of pictures) if (marked.has(p.cite_id)) placedBefore.add(p.url);
    });
  }

  const renderCite = (n: number, key: string): ReactNode | null => {
    if (known === null) {
      // Older answer: the delivered list is gone. Keep the mark visible but inert (never a guessed source).
      return (
        <span key={key} className={styles.markPlain} data-cite={n}>
          [{n}]
        </span>
      );
    }
    if (!known.has(n)) return null; // an unknown ref stays plain text
    const cls = [
      styles.mark,
      activeCiteId === n ? styles.markActive : "",
      hoverCiteId === n ? styles.markHover : "",
    ]
      .filter(Boolean)
      .join(" ");
    const title = citeLabel?.(n);
    return (
      <button
        key={key}
        type="button"
        className={cls}
        data-cite={n}
        aria-label={title ? `Source ${n}: ${title}` : `Source ${n}`}
        aria-pressed={activeCiteId === n}
        onClick={() => onCiteClick?.(n)}
        onMouseEnter={() => onCiteHover?.(n)}
        onMouseLeave={() => onCiteHover?.(null)}
        onFocus={() => onCiteHover?.(n)}
        onBlur={() => onCiteHover?.(null)}
      >
        {n}
      </button>
    );
  };

  const cls = [
    styles.answer,
    hideCitations ? styles.hideCites : "",
    hoverCiteId !== null ? styles.focusing : "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <div
      className={cls}
      data-hide-citations={hideCitations ? "true" : undefined}
      lang={language && language !== "und" ? language : undefined}
      dir={dir}
    >
      {segments.map((seg, i) =>
        seg.kind === "tension" ? (
          <TensionCallout
            key={`t-${i}`}
            subject={seg.subject}
            poles={seg.poles}
            onClaimSources={onClaimSources}
            hideCitations={hideCitations}
          />
        ) : (
          <Markdown
            key={`m-${i}`}
            markdown={seg.markdown}
            citations={citations ?? []}
            renderCite={renderCite}
            afterCites={segmentAfter.get(i)}
            className={styles.prose}
          />
        ),
      )}
    </div>
  );
}
