// Session 141 lane UIWIRE: the pure rules behind Consolidate (DESIGN §4.3), Copy conversation (§4.4), the [n] marks
// outside answers (§4.2), the page revision a source was cited at (§5.3) and a stored turn still running elsewhere.
import { describe, expect, it } from "vitest";

import type { Citation, ConversationDetail, ConversationTurn } from "../../api/types";
import { type ConvSource, type ConvTurn, convReducer, initialConvState } from "../askReducer";
import { pageRevisionText } from "./SourceStatus";
import {
  CONSOLIDATE_MIN_TURNS,
  citeParts,
  consolidatable,
  consolidateReady,
  conversationMarkdown,
} from "./conversationModel";

const cite = (n: number): Citation => ({
  cite_id: n,
  kind: "chunk",
  ref_id: `chunk-${n}`,
  title: `Doc ${n}`,
  page_kind: null,
  source_type: "techdoc",
  language: "en",
  page: 1,
  visual: false,
});

function turn(i: number, over: Partial<ConvTurn> = {}): ConvTurn {
  return {
    traceId: `t-${i}`,
    query: `Q${i}`,
    markdown: `Answer ${i} [${i + 1}].`,
    status: "confirmed",
    citations: [cite(i + 1)],
    citationsReason: "persisted",
    postCheck: null,
    coverage: null,
    answerLanguage: "en",
    createdAt: null,
    origin: "stored",
    turnIndex: i,
    kind: i === 0 ? "initial" : "drilldown",
    userText: `Q${i}`,
    reading: null,
    attempt: 1,
    attempts: 1,
    turnError: null,
    interrupted: false,
    ...over,
  };
}

const src = (n: number, over: Partial<ConvSource> = {}): ConvSource => ({
  citeN: n,
  citation: cite(n),
  available: true,
  firstTraceId: "t-0",
  ...over,
});

describe("Consolidate is offered once two turns have answered", () => {
  it("counts answered, evidence-bearing, non-consolidated turns only", () => {
    expect(CONSOLIDATE_MIN_TURNS).toBeGreaterThanOrEqual(2);
    const n = CONSOLIDATE_MIN_TURNS;
    const answered = Array.from({ length: n }, (_, i) => turn(i));
    expect(consolidateReady(answered)).toBe(true);
    expect(consolidateReady(answered.slice(0, n - 1))).toBe(false);
    // Each kind of non-answer, in place of one answered turn, takes the conversation below the bar.
    const spoilers: Partial<ConvTurn>[] = [
      { turnError: "boom" },
      { interrupted: true },
      { stillRunning: true },
      { kind: "consolidated" },
      {
        citations: [],
        markdown: "The corpus does not contain information that answers this question.",
      },
      { postCheck: { empty_selection: true } },
    ];
    for (const sp of spoilers) {
      const t = turn(n - 1, sp);
      expect(consolidatable(t)).toBe(false);
      expect(consolidateReady([...answered.slice(0, n - 1), t])).toBe(false);
    }
  });
});

describe("citeParts: only the conversation's numbers become marks", () => {
  it("splits known [n], leaves unknown brackets as text", () => {
    expect(citeParts("compare [3] and [5] in [2024]", new Set([3, 5]))).toEqual([
      { text: "compare " },
      { cite: 3 },
      { text: " and " },
      { cite: 5 },
      { text: " in [2024]" },
    ]);
    expect(citeParts("no marks [0] [x]", new Set([1]))).toEqual([{ text: "no marks [0] [x]" }]);
    expect(citeParts("[1]", new Set([1]))).toEqual([{ cite: 1 }]);
  });
});

describe("conversationMarkdown (Copy conversation)", () => {
  it("every turn in order, the answer with its marks, then one Sources list of what the turns cite", () => {
    const md = conversationMarkdown(
      "Pump rating",
      [
        turn(1, {
          userText: "Seals?",
          markdown: "Yearly [2].\n\n> ℹ Coverage: 1 of 1 statements cited.",
          postCheck: { coverage: { cited: 1 } },
        }),
        turn(0, { userText: "Rated?", markdown: "16 bar [1]." }),
        turn(2, {
          userText: "",
          kind: "consolidated",
          markdown: "## Rating\n\n16 bar [1]; seals yearly [2].",
        }),
        turn(3, { userText: "More?", interrupted: true }),
      ],
      { 1: src(1), 2: src(2, { available: false }), 3: src(3) },
    );
    expect(
      md.startsWith("# Pump rating\n\n## 1. Rated?\n\n16 bar [1].\n\n## 2. Seals?\n\nYearly [2]."),
    ).toBe(true);
    expect(md).toContain("## 3. Consolidated answer\n\n## Rating\n\n16 bar [1]; seals yearly [2].");
    expect(md).toContain("## 4. More?\n\n_This turn was interrupted before it finished._");
    // Sources: cited numbers only ([3] was delivered, never cited), the unavailable one says so.
    expect(md).toContain("## Sources\n\n[1] Doc 1\n[2] Doc 2 (no longer available)\n");
    expect(md).not.toContain("[3] Doc 3");
    expect(md).not.toContain("Coverage:"); // the coverage line is page chrome, as on screen
  });
});

describe("reducer: consolidate steps, page revisions, a turn still running elsewhere", () => {
  it("a consolidation starts with outline/sections/checks and no interpreter even after turns", () => {
    const s = convReducer(
      { ...initialConvState, turns: [turn(0), turn(1)] },
      { type: "convStart", userText: "", answerLanguage: "auto", action: "consolidate" },
    );
    expect(s.running?.action).toBe("consolidate");
    expect(s.running?.followUp).toBe(false);
    expect(s.running?.steps.map((x) => x.key)).toEqual([
      "outlining",
      "writing_section",
      "checking",
      "done",
    ]);
    // The single-call path reports composing + tokens: those steps join, the outline steps end "skipped".
    let r = convReducer(s, { type: "convProgress", stage: "composing", now: 1 });
    r = convReducer(r, { type: "convToken", delta: "x", now: 2 });
    r = convReducer(r, { type: "convProgress", stage: "checking", now: 3 });
    const st = Object.fromEntries(r.running!.steps.map((x) => [x.key, x.status]));
    expect(st).toMatchObject({
      reasoning: "done",
      writing: "done",
      outlining: "skipped",
      writing_section: "skipped",
      checking: "active",
    });
  });

  const detail = (
    turns: ConversationTurn[],
    sources: ConversationDetail["sources"],
  ): ConversationDetail => ({
    conversation: {
      conversation_id: "c-1",
      title: "T",
      answer_language: null,
      starred: false,
      archived: false,
      created_at: "x",
      updated_at: "x",
    },
    kb_changed: true,
    sources,
    turns,
  });
  const stored = (over: Partial<ConversationTurn>): ConversationTurn => ({
    trace_id: "t-0",
    turn_index: 0,
    attempt: 1,
    turn_kind: "initial",
    user_text: "Q",
    standalone_query: null,
    interpretation: null,
    finished_at: null,
    turn_error: null,
    interrupted: false,
    answer: null,
    attempts: 1,
    ...over,
  });

  it("a page source keeps the revision it was cited at (stored rev, else the payload's)", () => {
    const pageCite = { ...cite(1), kind: "page" as const, ref_id: "p-1", page_kind: "entity" };
    const s = convReducer(initialConvState, {
      type: "convLoaded",
      detail: detail(
        [],
        [
          {
            cite_n: 1,
            kind: "page",
            ref_id: "p-1",
            rev: 3,
            first_trace_id: "t-0",
            available: true,
            payload: pageCite,
          },
          {
            cite_n: 2,
            kind: "page",
            ref_id: "p-2",
            rev: null,
            first_trace_id: "t-0",
            available: true,
            payload: { ...pageCite, cite_id: 2, ref_id: "p-2", rev: 7 },
          },
          {
            cite_n: 3,
            kind: "chunk",
            ref_id: "c-3",
            rev: null,
            first_trace_id: null,
            available: false,
            payload: cite(3),
          },
        ],
      ),
    });
    expect(s.conversation?.kbChanged).toBe(true);
    expect(s.conversation?.sources[1].rev).toBe(3);
    expect(s.conversation?.sources[2].rev).toBe(7);
    expect(s.conversation?.sources[3].rev).toBeNull();
    expect(s.conversation?.sources[3].available).toBe(false);
  });

  it("no answer, no error, not interrupted, not finished = still running (not 'no answer')", () => {
    const s = convReducer(initialConvState, {
      type: "convLoaded",
      detail: detail(
        [
          stored({ trace_id: "a", turn_index: 0 }),
          stored({ trace_id: "b", turn_index: 1, finished_at: "2026-11-07T10:00:00Z" }),
          stored({ trace_id: "c", turn_index: 2, interrupted: true }),
        ],
        [],
      ),
    });
    const [running, done, interrupted] = s.turns;
    expect(running.stillRunning).toBe(true);
    expect(running.turnError).toBeNull();
    expect(done.stillRunning).toBe(false);
    expect(done.turnError).toBe("This turn has no answer.");
    expect(interrupted.stillRunning).toBe(false);
    expect(interrupted.interrupted).toBe(true);
  });
});

describe("pageRevisionText", () => {
  it("drops the title line and the source markers, keeps entity names and code", () => {
    expect(
      pageRevisionText(
        "# Pump P-1\n\nMade by [[Acme]] [[c:12]].\nRated 16 bar [[claim:abc-1]].\n```\n[[c:9]]\n```",
      ),
    ).toBe("Made by Acme.\nRated 16 bar.\n```\n[[c:9]]\n```");
  });

  it("drops a relation's marker like any other source marker", () => {
    expect(
      pageRevisionText("It uses the seal [[rel:a-1]] [[c:4]].\n- [[rel:a-2]]\n[[rel:a-3]] Then."),
    ).toBe("It uses the seal.\nThen.");
  });

  it("shows a link that carries its id as the name, whatever the name holds", () => {
    const id = "0a000000-0000-4000-8000-00000000000a";
    expect(
      pageRevisionText(`- → [[${id}|Twin]]\n- → [[${id}|A | B [mk 2]]]\n[[${id}|Twin]] [[c:4]].`),
    ).toBe("- → Twin\n- → A | B [mk 2]\nTwin.");
  });

  it("leaves every line without a marker byte for byte, and drops list items that held only markers (r1 F1)", () => {
    const src =
      "> - [[claim:abc]]\n> - [[claim:def]]\n> - kept [[claim:x]]\n\nSee Pump A , rated 16 bar [[c:4]].\n| x : y | z |\n- [[c:1]]\n1. [[c:2]] [[c:3]]\n[[c:5]] Leading marker.";
    expect(pageRevisionText(src)).toBe(
      "> - kept\n\nSee Pump A , rated 16 bar.\n| x : y | z |\nLeading marker.",
    );
    // A marker-free line comes back identical, whitespace before punctuation included.
    expect(pageRevisionText("A : b , c ; d !")).toBe("A : b , c ; d !");
  });
});
