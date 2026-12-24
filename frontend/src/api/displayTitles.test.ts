// R-147-197: a response's `display_titles` (beside the citations) reach the citation objects the screens render; a
// response without them passes through as the same object. Synthetic ids and names only.
import { describe, expect, it } from "vitest";

import { titledConversation, titledFinal, titledTrace } from "./displayTitles";
import type { AskFinal, ConversationDetail, TraceRow } from "./types";

const point = { cite_id: 1, chunk_id: "k1", doc_title: "a.pdf" };
const chunk = { cite_id: 2, kind: "chunk", ref_id: "k2", title: "b.pdf" };
const claim = { cite_id: 3, kind: "claim_row", ref_id: "k1", title: "a.pdf" };
const page = { cite_id: 4, kind: "page", ref_id: "k1", title: "Topic" };
const cites = [point, chunk, claim, page];
const display_titles = { k1: "Title A" };

describe("display titles at the API boundary", () => {
  it("a final frame: point and claim-row cites are titled, an untitled chunk and a page are not", () => {
    const f = { citations: cites, sources_added: [{ cite_n: 1, ...point }], display_titles };
    const out = titledFinal(f as unknown as AskFinal);
    expect(out.citations).toEqual([
      { ...point, display_title: "Title A" },
      chunk,
      { ...claim, display_title: "Title A" },
      page,
    ]);
    expect(out.sources_added?.[0].display_title).toBe("Title A");
    expect(point).not.toHaveProperty("display_title"); // the wire object is not edited
  });

  it("a stored trace and a stored conversation", () => {
    const row = { answer: { citations: cites, display_titles } } as unknown as TraceRow;
    expect(titledTrace(row).answer?.citations?.[0].display_title).toBe("Title A");
    const d = {
      sources: [{ cite_n: 1, payload: point }],
      turns: [{ answer: { citations: [chunk, claim] } }, { answer: null }],
      display_titles,
    } as unknown as ConversationDetail;
    const out = titledConversation(d);
    expect(out.sources[0].payload).toEqual({ ...point, display_title: "Title A" });
    expect(out.turns[0].answer?.citations?.map((c) => c.display_title)).toEqual([
      undefined,
      "Title A",
    ]);
    expect(out.turns[1].answer).toBeNull();
  });

  it("no `display_titles` (none to show, the lever off, an older server): the same object", () => {
    const f = { citations: cites } as unknown as AskFinal;
    const row = { answer: { citations: null } } as unknown as TraceRow;
    const bare = { answer: null } as unknown as TraceRow;
    const d = { sources: [], turns: [] } as unknown as ConversationDetail;
    expect(titledFinal(f)).toBe(f);
    expect(titledTrace(row)).toBe(row);
    expect(titledTrace(bare)).toBe(bare);
    expect(titledConversation(d)).toBe(d);
  });
});
