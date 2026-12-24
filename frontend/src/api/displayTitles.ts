// The stored titles of an answer's source documents (owner R-147-197). The server sends them BESIDE the citations
// (`display_titles`: chunk id -> title, src/km/titles/overlay.py), never in them: a citation is the stored record of
// what was delivered. Here, where a response enters the client, each title is put on its citation OBJECT as
// `display_title`, so every place that renders a citation has it. View state only: no request sends a citation back.
import type { AskFinal, ConversationDetail, DisplayTitles, TraceRow } from "./types";

/** `cite` with its document's title, or `cite` itself (same object) when it has none. A page cite names no document. */
function titled<T>(cite: T, titles: DisplayTitles): T {
  const c = cite as { kind?: unknown; chunk_id?: unknown; ref_id?: unknown };
  if (c.kind === "page") return cite;
  const id = c.chunk_id ?? c.ref_id;
  const title = typeof id === "string" && Object.hasOwn(titles, id) ? titles[id] : null;
  return title ? { ...cite, display_title: title } : cite;
}

export function titledFinal(f: AskFinal): AskFinal {
  const t = f.display_titles;
  if (!t) return f;
  return {
    ...f,
    citations: f.citations?.map((c) => titled(c, t)),
    sources_added: f.sources_added?.map((s) => titled(s, t)),
  };
}

export function titledTrace(row: TraceRow): TraceRow {
  const t = row?.answer?.display_titles;
  if (!row?.answer?.citations || !t) return row;
  return {
    ...row,
    answer: { ...row.answer, citations: row.answer.citations.map((c) => titled(c, t)) },
  };
}

export function titledConversation(d: ConversationDetail): ConversationDetail {
  const t = d?.display_titles;
  if (!t) return d;
  return {
    ...d,
    sources: d.sources?.map((s) => ({ ...s, payload: titled(s.payload, t) })),
    turns: d.turns?.map((turn) =>
      turn.answer?.citations
        ? {
            ...turn,
            answer: { ...turn.answer, citations: turn.answer.citations.map((c) => titled(c, t)) },
          }
        : turn,
    ),
  };
}
