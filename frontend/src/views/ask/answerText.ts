// Answer-text helpers for the Ask page (session 138 lane L-A): split the code-appended coverage line off the
// delivered markdown, drop the user-facing flag notice (OI-778), and build the two copy formats (OI-786).
//
// The coverage split MIRRORS src/km/retrieval/coverage.py split_coverage_line / answer_body:
//   - only the LAST line, only in append_coverage_line's exact shape (the line alone, or the body + ONE blank
//     line + the line, with the body carrying no trailing whitespace);
//   - only when the line opens with COVERAGE_PREFIX ("> ℹ ") + a template head;
//   - only when post_check carries a "coverage" record, or `consolidated: true` (a consolidated conversation turn,
//     whose conversation-coverage line Consolidate appends last). A live `final` event carries no post_check, so the
//     caller passes `undefined` ("unknown") there; a stored answer passes its real post_check (null or an
//     object without "coverage" disables the split, exactly like the backend).
// The head check is looser than coverage_heads() on purpose: it keys on each template language's opening word
// ("Coverage:", "Охват:", ...) so a new template key inside a known language (session 138 B5) still splits.
// Pinned by answerText.test.ts fixtures over en/ru/zh/es (and de), and fa (rtl.test.tsx; the conversation line too).

import { CITE_NUM, CITE_NUM_NZ, citeNumber } from "../../components/bidi";

export const COVERAGE_PREFIX = "> ℹ ";

/** The opening word of every COVERAGE_TEMPLATES language (coverage.py). */
export const COVERAGE_HEADS: readonly string[] = [
  "Coverage:",
  "Охват:",
  "覆盖范围：",
  "Abdeckung:",
  "Cobertura:",
  // NEEDS NATIVE CHECK (Farsi DESIGN §2.7 / §2.10 item 6): must equal the fa COVERAGE_TEMPLATES opening word in
  // coverage.py (lane L-ACT's backend half) byte for byte; pinned since the session-141b merge by
  // tests/unit/retrieval/test_coverage_heads_frontend_pin.py.
  "پوشش:",
  // Session 141 integration I3: Consolidate's conversation-coverage line (CONVERSATION_COVERAGE_TEMPLATES).
  "Conversation coverage:",
  "Охват беседы:",
  "对话覆盖：",
  "Gesprächsabdeckung:",
  "Cobertura de la conversación:",
  // NEEDS NATIVE CHECK (session 142 lane fa-ui, OI-860): the fa conversation-coverage head. It must equal the fa
  // CONVERSATION_COVERAGE_TEMPLATES text up to its colon byte for byte, the half-space (U+200C, written as an
  // escape so it is visible) included; pinned by tests/unit/retrieval/test_coverage_heads_frontend_pin.py. It
  // stays AFTER the fa answer head above: readers that want "the" fa head take the first Arabic-script entry.
  "پوشش گفت\u200cوگو:",
];

/** post_checks.FLAG_NOTE — the "statements were removed" notice the pipeline appends to a flagged answer.
 * OI-778: no draft-failure notice reaches the user; the admin stats carry it. Exact match only. */
export const FLAG_NOTE =
  "> ⚠ Some statements were removed because they lacked resolvable citations.";

export interface SplitAnswer {
  /** The composer's answer text (what the prose pane renders). */
  body: string;
  /** The coverage sentence without its "> ℹ " prefix, or null when the answer carries none. */
  coverage: string | null;
}

function isCoverageLine(line: string): boolean {
  if (!line.startsWith(COVERAGE_PREFIX)) return false;
  const rest = line.slice(COVERAGE_PREFIX.length);
  return COVERAGE_HEADS.some((h) => rest.startsWith(h));
}

/** Mirror of coverage.split_coverage_line. `postCheck === undefined` = unknown (live stream): split by shape. */
export function splitCoverage(
  markdown: string | null | undefined,
  postCheck?: Record<string, unknown> | null,
): SplitAnswer {
  const md = markdown ?? "";
  if (
    postCheck !== undefined &&
    (postCheck === null || !("coverage" in postCheck || postCheck.consolidated === true))
  ) {
    return { body: md, coverage: null };
  }
  const nl = md.lastIndexOf("\n");
  const last = md.slice(nl + 1);
  if (!isCoverageLine(last)) return { body: md, coverage: null };
  const sentence = last.slice(COVERAGE_PREFIX.length);
  if (md === last) return { body: "", coverage: sentence };
  let body = md.slice(0, md.length - last.length);
  if (!body.endsWith("\n\n")) return { body: md, coverage: null };
  body = body.slice(0, -2);
  if (!body || body !== body.replace(/\s+$/u, "")) return { body: md, coverage: null };
  return { body, coverage: sentence };
}

/** Remove the FLAG_NOTE line (and the blank line that separated it) — display and copy only. */
export function stripFlagNote(markdown: string): string {
  if (!markdown.includes(FLAG_NOTE)) return markdown;
  const lines = markdown.split("\n").filter((l) => l !== FLAG_NOTE);
  return lines
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .replace(/\s+$/u, "");
}

/** The answer body the page shows: coverage split off, flag notice dropped. */
export function displayAnswer(
  markdown: string | null | undefined,
  postCheck?: Record<string, unknown> | null,
): SplitAnswer {
  const { body, coverage } = splitCoverage(markdown, postCheck);
  return { body: stripFlagNote(body), coverage };
}

// [n] citation marks (and the space before them), and the tension callout's [[claim:<id>]] markers. Code (fenced
// blocks and `inline code`) is left untouched: the prose renderer never makes a citation mark there either.
// Persian / Arabic-Indic digits are accepted too (Farsi DESIGN §2.10 item 4; the backend guarantees ASCII).
const CITE_MARK = new RegExp(`[ \\t\\u00a0]*\\[${CITE_NUM_NZ}\\]`, "g");
const CITE_ONE = new RegExp(`\\[(${CITE_NUM})\\]`);
const CITE_ALL = new RegExp(`\\[(${CITE_NUM})\\]`, "g");
const SOURCE_MARKER = /[ \t\u00a0]*\[\[[a-z_]+:[^\]\n]+\]\]/g;

/** The delivered cite ids, when known: only THOSE [n] are sourcing marks (review m7 — a "[2024]" in prose that is
 * not a delivered cite stays in the copy, exactly as the renderer leaves it as text). null/undefined = unknown
 * (an older answer whose list is gone, where the renderer shows every [n] as a mark): strip every [n]. */
export type CiteIds = ReadonlySet<number> | null | undefined;

function stripLine(line: string, citeIds: CiteIds): string {
  const cite = (m: string) => {
    if (!citeIds) return "";
    const n = citeNumber(CITE_ONE.exec(m)?.[1] ?? "");
    return citeIds.has(n) ? "" : m;
  };
  // Even segments are prose, odd segments are inline code.
  return line
    .split("`")
    .map((seg, i) => (i % 2 === 1 ? seg : seg.replace(SOURCE_MARKER, "").replace(CITE_MARK, cite)))
    .join("`");
}

/** The delivered cite id set of a citation list (null when the list is unknown). */
export function citeIdSet(citations: readonly { cite_id: number }[] | null | undefined): CiteIds {
  return citations ? new Set(citations.map((c) => c.cite_id)) : null;
}

/** Strip the sourcing marks from one markdown string (no other change). */
export function stripSourcing(markdown: string, citeIds?: CiteIds): string {
  let inFence = false;
  return markdown
    .split("\n")
    .map((line) => {
      if (/^\s*```/.test(line)) {
        inFence = !inFence;
        return line;
      }
      return inFence ? line : stripLine(line, citeIds);
    })
    .join("\n");
}

/**
 * "Copy Markdown": the answer as Markdown without sourcing — no [n] marks, no [[claim:]] markers, no coverage
 * line, no flag notice and no "Verified answer" label (the label is page chrome, never part of the text).
 */
export function toCopyMarkdown(
  markdown: string | null | undefined,
  postCheck?: Record<string, unknown> | null,
  citeIds?: CiteIds,
): string {
  const { body } = displayAnswer(markdown, postCheck);
  return stripSourcing(body, citeIds)
    .replace(/[ \t]+$/gmu, "")
    .trim();
}

/** "Copy text": the same content as plain text (Markdown syntax removed, structure kept as lines). */
export function toCopyText(
  markdown: string | null | undefined,
  postCheck?: Record<string, unknown> | null,
  citeIds?: CiteIds,
): string {
  const md = toCopyMarkdown(markdown, postCheck, citeIds);
  const out: string[] = [];
  for (const raw of md.split("\n")) {
    let line = raw;
    if (/^\s*```/.test(line)) continue; // fence delimiters only; fenced content stays as-is
    if (/^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes("-"))
      continue; // table rule
    line = line.replace(/^\s*>\s?/, ""); // blockquote
    line = line.replace(/^#{1,6}\s+/, ""); // heading
    line = line.replace(/^(\s*)[-*]\s+/, "$1• "); // bullet
    if (/^\s*\|.*\|\s*$/.test(line)) {
      line = line
        .trim()
        .replace(/^\||\|$/g, "")
        .split("|")
        .map((c) => c.trim())
        .join("\t");
    }
    line = line.replace(/\*\*([^*]+)\*\*/g, "$1").replace(/`([^`]+)`/g, "$1");
    out.push(line);
  }
  return out.join("\n").trim();
}

/** The cite ids the answer text actually MARKS (review M4): every `[n]` outside code — the same places the prose
 * renderer turns into a mark. The rail lists these first ("Cited"), the rest of the delivered context after. */
export function markedCiteIds(markdown: string | null | undefined): Set<number> {
  const out = new Set<number>();
  let inFence = false;
  for (const line of (markdown ?? "").split("\n")) {
    if (/^\s*```/.test(line)) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;
    line.split("`").forEach((seg, i) => {
      if (i % 2 === 1) return;
      for (const m of seg.matchAll(CITE_ALL)) out.add(citeNumber(m[1]));
    });
  }
  return out;
}

/** The answer-only templates of an empty selection (ask.py EMPTY_SELECTION_ANSWER) and the zero-assertion note
 * (post_checks.EMPTY_ANSWER_NOTE). Exact matches only. */
export const EMPTY_SELECTION_ANSWERS: readonly string[] = [
  "Корпус не содержит информации, позволяющей ответить на этот вопрос.",
  "The corpus does not contain information that answers this question.",
  "语料库中没有可以回答此问题的信息。",
  "Das Korpus enthält keine Informationen, die diese Frage beantworten.",
  "El corpus no contiene información que responda a esta pregunta.",
  // NEEDS NATIVE CHECK (session 142 lane fa-ui, strings review F5, D-22): ask.py EMPTY_SELECTION_ANSWER["fa"], byte
  // for byte (tests/unit/retrieval/test_fa_strings_fold.py keeps the two files in step).
  "در مجموعه اسناد، اطلاعاتی برای پاسخ به این پرسش وجود ندارد.",
];
export const EMPTY_ANSWER_NOTE = "> ⚠ The generated answer contained no verifiable statement.";

/** Review M2: a turn that found NO evidence — an empty selection (stored post_check flag, or the template text on
 * a live answer), the zero-assertion note, or zero delivered citations. Such a turn is labelled "No answer found in
 * the corpus", never "Verified answer". */
export function isNoEvidence(
  body: string,
  citations: readonly unknown[] | null,
  postCheck?: Record<string, unknown> | null,
): boolean {
  if (postCheck && postCheck.empty_selection === true) return true;
  // Fold-verify NEW-1: a tension-only answer (the mechanically rendered conflict callout, no page/chunk block survived)
  // also delivers zero citations but IS evidence — never label it "No answer found".
  const hasTension =
    /^>\s*⚖\s*\*\*Conflicting sources:\*\*/m.test(body) || body.includes("[[claim:");
  if (Array.isArray(citations) && citations.length === 0 && !hasTension) return true;
  const t = body.trim();
  if (EMPTY_SELECTION_ANSWERS.includes(t)) return true;
  return t.split("\n").some((l) => l.trim() === EMPTY_ANSWER_NOTE);
}
