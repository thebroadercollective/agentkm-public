// Pure helpers of the conversation page (session 141 lane UISHELL; DESIGN §4.1-§4.2). Kept out of the components
// so each rule has its own unit test.
import type { AskInterpretation, Citation, InterpretationKind, TurnKind } from "../../api/types";
import type { ConvSource, ConvTurn } from "../askReducer";
import { citeTitle } from "../../components/CitationRail";
import { displayAnswer, isNoEvidence, markedCiteIds } from "./answerText";

/** Plain-language names of the turn kinds (DESIGN §6.3). */
export const KIND_LABEL: Record<TurnKind, string> = {
  initial: "Question",
  drilldown: "Drill-down",
  new_aspect: "New aspect",
  reshape: "Reshape",
  consolidated: "Consolidated answer",
};

export interface Reading {
  kind: InterpretationKind;
  kindLabel: string;
  /** "Searching for: …", or the reshape sentence (no new search). */
  main: string;
  /** "Following up on [3], [5]" when focus sources were named. */
  focus: string | null;
  /** Visible notes: the interpreter fell back (no silent degradation, DESIGN §2.7) / a correction was read. */
  notes: string[];
}

export const RESHAPE_TEXT = "Reworking the previous answer — no new search";

export function citeList(ns: readonly number[]): string {
  return ns.map((n) => `[${n}]`).join(", ");
}

/** The reading chip's text for a follow-up (DESIGN §4.1, principle 3: the reading is always visible). */
export function readingOf(r: AskInterpretation): Reading {
  const notes: string[] = [];
  if (r.degraded)
    notes.push("The follow-up could not be read precisely, so it was searched as a new question.");
  if (r.correction) notes.push("Read as a correction of the earlier answer.");
  return {
    kind: r.kind,
    kindLabel: KIND_LABEL[r.kind] ?? r.kind,
    main: r.kind === "reshape" ? RESHAPE_TEXT : `Searching for: ${r.standalone_query}`,
    focus: r.focus_cites.length > 0 ? `Following up on ${citeList(r.focus_cites)}` : null,
    notes,
  };
}

/** The `[n]`s a turn's DISPLAYED answer marks (coverage line and flag note excluded, as the rail does today). */
export function turnMarks(t: ConvTurn): Set<number> {
  if (t.turnError !== null || t.interrupted) return new Set();
  return markedCiteIds(displayAnswer(t.markdown, t.postCheck).body);
}

export interface RailGroups {
  thisTurn: Citation[];
  earlier: Citation[];
  inContext: Citation[];
}

/** DESIGN §4.2: the conversation's sources by global number — cited in the selected turn, cited in another turn,
 * then delivered but never cited. Each group is in number order. */
export function railGroups(
  sources: Record<number, ConvSource>,
  turns: readonly ConvTurn[],
  selectedTurnIndex: number | null,
): RailGroups {
  const here = new Set<number>();
  const elsewhere = new Set<number>();
  for (const t of turns) {
    const marks = turnMarks(t);
    for (const n of marks) (t.turnIndex === selectedTurnIndex ? here : elsewhere).add(n);
  }
  const all = Object.values(sources).sort((a, b) => a.citeN - b.citeN);
  const out: RailGroups = { thisTurn: [], earlier: [], inContext: [] };
  for (const s of all) {
    if (here.has(s.citeN)) out.thisTurn.push(s.citation);
    else if (elsewhere.has(s.citeN)) out.earlier.push(s.citation);
    else out.inContext.push(s.citation);
  }
  return out;
}

/** `#t<n>` -> n (DESIGN §4.4); anything else -> null. */
export function parseTurnHash(hash: string | null | undefined): number | null {
  const m = /^#t(\d{1,6})$/.exec(hash ?? "");
  return m ? Number(m[1]) : null;
}

/** The conversation page's URL for a conversation (and optionally one turn). */
export function conversationPath(conversationId: string, turnIndex?: number | null): string {
  const base = `/ask/c/${encodeURIComponent(conversationId)}`;
  return turnIndex === undefined || turnIndex === null ? base : `${base}#t${turnIndex}`;
}

/** DESIGN §4.3: a turn Consolidate counts — answered (not an error / interrupted / still running / no-evidence) and
 * not itself a consolidation (a later Consolidate excludes earlier consolidated turns from its inputs). */
export function consolidatable(t: ConvTurn): boolean {
  if (t.turnError !== null || t.interrupted || t.stillRunning === true) return false;
  if (t.kind === "consolidated") return false;
  const { body } = displayAnswer(t.markdown, t.postCheck);
  return !isNoEvidence(body, t.citations, t.postCheck);
}

/** Turns that finished with an answer of any kind (no error / interruption / still running) — the consolidate hint
 * uses it to say WHY the button is off when two answered but fewer than two count (r1 F11). */
export function answeredCount(turns: readonly ConvTurn[]): number {
  return turns.filter((t) => t.turnError === null && !t.interrupted && t.stillRunning !== true)
    .length;
}

/** Consolidate is offered once at least `min` turns have answered (DESIGN §4.3: two). */
export const CONSOLIDATE_MIN_TURNS = 2;

export function consolidateReady(turns: readonly ConvTurn[]): boolean {
  return turns.filter(consolidatable).length >= CONSOLIDATE_MIN_TURNS;
}

/** One piece of a text that may carry `[n]` marks: plain text, or a global number the conversation knows. */
export type CitePart = { text: string } | { cite: number };

/** Split `text` on `[n]` where n is a KNOWN global number (anything else, e.g. "[2024]", stays text). */
export function citeParts(text: string, known: ReadonlySet<number>): CitePart[] {
  const out: CitePart[] = [];
  let last = 0;
  for (const m of text.matchAll(/\[([1-9]\d{0,5})\]/g)) {
    const n = Number(m[1]);
    if (!known.has(n)) continue;
    const at = m.index ?? 0;
    if (at > last) out.push({ text: text.slice(last, at) });
    out.push({ cite: n });
    last = at + m[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}

/** "Copy conversation" (DESIGN §4.4): every answered turn as Markdown — its question as a heading, the answer
 * body with its [n] marks (coverage line and flag notice dropped, as on screen), then one "Sources" list of every
 * global number the turns cite, in number order. Turns without an answer are listed as such (never dropped). */
export function conversationMarkdown(
  title: string,
  turns: readonly ConvTurn[],
  sources: Record<number, ConvSource>,
): string {
  const parts: string[] = [`# ${title.trim() || "Conversation"}`];
  const cited = new Set<number>();
  for (const t of [...turns].sort((a, b) => a.turnIndex - b.turnIndex)) {
    const q = t.userText.trim() || KIND_LABEL[t.kind] || "Question";
    parts.push(`## ${t.turnIndex + 1}. ${q.replace(/\s+/g, " ")}`);
    if (t.turnError !== null || t.interrupted || t.stillRunning === true) {
      parts.push(
        t.interrupted
          ? "_This turn was interrupted before it finished._"
          : t.stillRunning === true
            ? "_This turn was still running._"
            : "_This turn did not finish._",
      );
      continue;
    }
    const { body } = displayAnswer(t.markdown, t.postCheck);
    parts.push(body.trim());
    for (const n of turnMarks(t)) if (n in sources) cited.add(n);
  }
  if (cited.size > 0) {
    const lines = [...cited]
      .sort((a, b) => a - b)
      .map((n) => {
        const s = sources[n];
        const unavailable = s.available ? "" : " (no longer available)";
        return `[${n}] ${citeTitle(s.citation)}${unavailable}`;
      });
    parts.push(`## Sources\n\n${lines.join("\n")}`);
  }
  return `${parts.join("\n\n")}\n`;
}
