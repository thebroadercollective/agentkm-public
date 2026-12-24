// Pure helpers for the sources rail (session 138 lane L-A): code-point excerpt windows, page lead
// paragraphs and display labels. Kept apart from the components so they are unit-testable.
import type { ChunkView } from "../api/types";
import { snapHighlight } from "./bidi";

export interface ExcerptWindow {
  pre: string;
  mark: string;
  post: string;
  /** True when text before / inside / after the window was cut (render an ellipsis). */
  preCut: boolean;
  markCut: boolean;
  postCut: boolean;
}

export interface WindowLimits {
  before: number;
  mark: number;
  after: number;
}

export const RAIL_LIMITS: WindowLimits = { before: 140, mark: 460, after: 110 };

/** Cut a code-point array to at most `n` from the END, preferring a whitespace boundary. */
function tail(cps: string[], n: number): [string, boolean] {
  if (cps.length <= n) return [cps.join(""), false];
  let s = cps.length - n;
  for (let i = s; i < Math.min(cps.length, s + 24); i++) {
    if (/\s/.test(cps[i])) {
      s = i + 1;
      break;
    }
  }
  return [cps.slice(s).join(""), true];
}

/** Cut a code-point array to at most `n` from the START, preferring a whitespace boundary. */
function head(cps: string[], n: number): [string, boolean] {
  if (cps.length <= n) return [cps.join(""), false];
  let e = n;
  for (let i = e; i > Math.max(0, e - 24); i--) {
    if (/\s/.test(cps[i])) {
      e = i;
      break;
    }
  }
  return [cps.slice(0, e).join(""), true];
}

/**
 * The visible window of a chunk view: some context before, the highlighted span, some context after.
 * Offsets are the server's CODE-POINT offsets into `view.text` (ChunkView's pinned excerpt frame), so the
 * text is sliced as a code-point array (never as UTF-16 units). A degenerate span yields mark = "".
 * `limits = null` returns the whole text (the passage modal).
 */
export function excerptWindow(
  view: Pick<ChunkView, "text" | "char_start" | "char_end">,
  limits: WindowLimits | null = RAIL_LIMITS,
): ExcerptWindow {
  const cps = Array.from(view.text);
  const s0 = Math.max(0, Math.min(view.char_start, cps.length));
  // Farsi DESIGN §2.10 item 7: display-only snap so the <mark> never splits a joined Arabic-script letter pair
  // (the identity on every other script; the text and the server offsets are unchanged).
  const [start, end] = snapHighlight(cps, s0, Math.max(s0, Math.min(view.char_end, cps.length)));
  const preCps = cps.slice(0, start);
  const markCps = cps.slice(start, end);
  const postCps = cps.slice(end);
  if (limits === null) {
    return {
      pre: preCps.join(""),
      mark: markCps.join(""),
      post: postCps.join(""),
      preCut: false,
      markCut: false,
      postCut: false,
    };
  }
  const [pre, preCut] = tail(preCps, limits.before);
  const [mark, markCut] = head(markCps, limits.mark);
  const [post, postCut] = markCut ? ["", postCps.length > 0] : head(postCps, limits.after);
  return { pre, mark, post, preCut, markCut, postCut };
}

/** A double bracket of a page's text: `[[<entity_id>|<name>]]`, a link to that very thing (groups 1 and 2; the name is
 * everything after the first `|`, brackets included), or any other, `[[<name>]]` as on a page written before the links
 * carried ids and `[[c:<id>]]` (group 3). The form is km.synth.types.plain_links' (OI-1390). */
export const PAGE_LINK =
  /\[\[(?:([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\|(.+?)\]\](?!\])|([^\]\n]+)\]\])/g;

/** A knowledge page's lead paragraph (the first prose paragraph), with its [[...]] markers removed. Returns
 * the text and the markers it carried (`c:<cluster>` / `claim:<id>`, the GET /pages/{id}/sources keys). */
export function pageLead(
  markdown: string | null,
  maxChars = 320,
): { text: string; markers: string[] } {
  if (!markdown) return { text: "", markers: [] };
  const paras = markdown.split(/\n\s*\n/);
  for (const para of paras) {
    const t = para.trim();
    if (!t || t.startsWith("#") || t.startsWith(">") || t.startsWith("|") || t.startsWith("```"))
      continue;
    const markers = Array.from(t.matchAll(/\[\[([a-z_]+:[^\]\n]+)\]\]/g), (m) => m[1]);
    const clean = t
      .replace(/\s*\[\[[^\]\n]+\]\]/g, "")
      .replace(/\*\*([^*]+)\*\*/g, "$1")
      .replace(/^[-*]\s+/gm, "")
      .replace(/\s+/g, " ")
      .trim();
    if (!clean) continue;
    const [text, cut] = head(Array.from(clean), maxChars);
    return { text: cut ? `${text}…` : text, markers: Array.from(new Set(markers)) };
  }
  return { text: "", markers: [] };
}

const SOURCE_TYPE_LABELS: Record<string, string> = {
  techdoc: "Technical document",
  paper: "Paper",
  standard: "Standard",
  manual: "Manual",
  email: "Email",
  html: "Web page",
  web: "Web page",
  pdf: "PDF",
  scan: "Scanned document",
  other: "Document",
};

export function sourceTypeLabel(sourceType: string | null | undefined): string {
  if (!sourceType) return "Document";
  const known = SOURCE_TYPE_LABELS[sourceType];
  if (known) return known;
  const s = sourceType.replace(/[_-]+/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** "Russian" for "ru" (English display names); the code itself when the runtime cannot name it. */
export function languageName(code: string | null | undefined): string | null {
  if (!code || code === "und") return null;
  try {
    const dn = new Intl.DisplayNames(["en"], { type: "language" });
    return dn.of(code) ?? code;
  } catch {
    return code;
  }
}
