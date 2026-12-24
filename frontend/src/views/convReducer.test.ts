// Session 141 lane UISHELL row 1: the conversation reducer {conversation, turns[], running} (DESIGN §9).
import { describe, expect, it } from "vitest";

import type {
  AskFinal,
  AskInterpretation,
  Citation,
  ConversationDetail,
  ConversationTurn,
} from "../api/types";
import {
  type ConvAction,
  type ConvState,
  convReducer,
  TOPIC_SWITCH_FALLBACK,
  convTurnFromStored,
  defaultTitle,
  initialConvState,
  noticeFromStored,
  sourceCitation,
} from "./askReducer";

const run = (actions: ConvAction[], from: ConvState = initialConvState) =>
  actions.reduce(convReducer, from);

const cite = (n: number, title = `Doc ${n}`): Citation => ({
  cite_id: n,
  kind: "chunk",
  ref_id: `chunk-${n}`,
  title,
  page_kind: null,
  source_type: "techdoc",
  language: "en",
  page: 1,
  visual: false,
});

const final = (over: Partial<AskFinal> = {}): AskFinal => ({
  answer_id: "a",
  status: "confirmed",
  markdown: "Rated 16 bar [1].",
  citations: [cite(1), cite(2)],
  query_language: "en",
  conversation_id: "c-1",
  turn_index: 0,
  attempt: 1,
  turn_kind: "initial",
  sources_added: [
    { cite_n: 1, ...cite(1) },
    { cite_n: 2, ...cite(2) },
  ],
  ...over,
});

const READING: AskInterpretation = {
  kind: "drilldown",
  standalone_query: "pump seals replacement",
  focus_cites: [1],
  focus_turn: 0,
  correction: false,
  degraded: false,
};

const firstTurn = (): ConvState =>
  run([
    { type: "convStart", userText: "What is the pump rated at?", answerLanguage: "auto", now: 0 },
    {
      type: "convMeta",
      meta: { trace_id: "t-0", conversation_id: "c-1", turn_index: 0, attempt: 1 },
    },
    { type: "convFinal", final: final(), now: 10 },
  ]);

describe("convReducer — turns stack, starting never resets the thread", () => {
  it("a first turn starts at Searching (no interpreter step) and lands as turn 0", () => {
    const started = run([{ type: "convStart", userText: "Q0", answerLanguage: "auto", now: 0 }]);
    expect(started.running?.followUp).toBe(false);
    expect(started.running?.steps.map((s) => s.key)).toEqual([
      "retrieving",
      "reasoning",
      "writing",
      "checking",
      "done",
    ]);
    expect(started.running?.steps[0].status).toBe("active");
    const s = firstTurn();
    expect(s.running).toBeNull();
    expect(s.conversation?.conversationId).toBe("c-1");
    expect(s.turns.map((t) => [t.turnIndex, t.traceId, t.kind])).toEqual([[0, "t-0", "initial"]]);
  });

  it("a follow-up opens with 'Reading your follow-up' and keeps the earlier turn", () => {
    const s = run(
      [{ type: "convStart", userText: "More on [1]?", answerLanguage: "auto", now: 20 }],
      firstTurn(),
    );
    expect(s.turns).toHaveLength(1);
    expect(s.running?.followUp).toBe(true);
    expect(s.running?.steps[0]).toMatchObject({
      key: "interpreting",
      label: "Reading your follow-up",
      status: "active",
    });
    const after = run(
      [
        { type: "convMeta", meta: { trace_id: "t-1", conversation_id: "c-1", turn_index: 1 } },
        { type: "convInterpretation", interpretation: READING },
        { type: "convProgress", stage: "retrieving", now: 21 },
      ],
      s,
    );
    expect(after.running?.reading).toEqual(READING);
    expect(after.running?.steps.find((x) => x.key === "interpreting")?.status).toBe("done");
    expect(after.running?.steps.find((x) => x.key === "retrieving")?.status).toBe("active");
    const done = run(
      [
        {
          type: "convFinal",
          final: final({
            turn_index: 1,
            turn_kind: "drilldown",
            markdown: "Yearly [1][3].",
            citations: [cite(1), cite(3)],
            sources_added: [{ cite_n: 3, ...cite(3) }],
          }),
        },
      ],
      after,
    );
    expect(done.turns.map((t) => [t.turnIndex, t.kind, t.userText])).toEqual([
      [0, "initial", "What is the pump rated at?"],
      [1, "drilldown", "More on [1]?"],
    ]);
    expect(done.turns[1].reading).toEqual(READING);
    expect(Object.keys(done.conversation!.sources).map(Number)).toEqual([1, 2, 3]);
  });

  it("a global number is assigned once: a later payload never overwrites an earlier source", () => {
    const s = run(
      [
        { type: "convStart", userText: "again", answerLanguage: "auto" },
        { type: "convMeta", meta: { trace_id: "t-1", turn_index: 1 } },
        {
          type: "convFinal",
          final: final({
            turn_index: 1,
            citations: [cite(1, "CHANGED")],
            sources_added: [{ cite_n: 1, ...cite(1, "CHANGED") }],
          }),
        },
      ],
      firstTurn(),
    );
    expect((s.conversation!.sources[1].citation as { title: string }).title).toBe("Doc 1");
  });

  it("a retry that re-announces every number is an idempotent upsert by cite_n (rehearsal F10)", () => {
    const base = firstTurn();
    const before = base.conversation!.sources;
    const retry = (s: ConvState, trace: string, attempt: number) =>
      run(
        [
          {
            type: "convStart",
            userText: "What is the pump rated at?",
            answerLanguage: "auto",
            retryOf: "t-0",
          },
          { type: "convMeta", meta: { trace_id: trace, turn_index: 0, attempt } },
          {
            type: "convFinal",
            final: final({
              attempt,
              citations: [cite(1), cite(2), cite(3)],
              // the server re-announces 1 and 2 (rows first delivered by ANY attempt of the turn) — twice over here
              sources_added: [
                { cite_n: 1, ...cite(1) },
                { cite_n: 2, ...cite(2) },
                { cite_n: 2, ...cite(2) },
                { cite_n: 3, ...cite(3) },
              ],
            }),
          },
        ],
        s,
      );
    const once = retry(base, "t-0b", 2);
    const twice = retry(once, "t-0c", 3);
    for (const s of [once, twice]) {
      expect(Object.keys(s.conversation!.sources).map(Number)).toEqual([1, 2, 3]);
      expect(s.conversation!.sources[1]).toEqual(before[1]);
      expect(s.conversation!.sources[2]).toEqual(before[2]);
      expect(s.turns).toHaveLength(1);
    }
    expect(twice.conversation!.sources).toEqual(once.conversation!.sources);
  });

  it("Retry replaces the retried (last) turn in place and counts the attempt", () => {
    const s = run(
      [
        {
          type: "convStart",
          userText: "What is the pump rated at?",
          answerLanguage: "auto",
          retryOf: "t-0",
        },
        { type: "convMeta", meta: { trace_id: "t-0b", turn_index: 0, attempt: 2 } },
        { type: "convFinal", final: final({ attempt: 2, markdown: "Second try [2]." }) },
      ],
      firstTurn(),
    );
    expect(s.turns).toHaveLength(1);
    expect(s.turns[0]).toMatchObject({
      traceId: "t-0b",
      attempt: 2,
      attempts: 2,
      markdown: "Second try [2].",
    });
  });

  it("Retry of turn 0 is not a follow-up; retry of a later turn is", () => {
    const base = firstTurn();
    expect(
      run([{ type: "convStart", userText: "x", answerLanguage: "auto", retryOf: "t-0" }], base)
        .running?.followUp,
    ).toBe(false);
    const two = run(
      [
        { type: "convStart", userText: "more", answerLanguage: "auto" },
        { type: "convMeta", meta: { trace_id: "t-1", turn_index: 1 } },
        { type: "convFinal", final: final({ turn_index: 1, turn_kind: "drilldown" }) },
      ],
      base,
    );
    const retry = convReducer(two, {
      type: "convStart",
      userText: "more",
      answerLanguage: "auto",
      retryOf: "t-1",
    });
    expect(retry.running).toMatchObject({ followUp: true, turnIndex: 1, retryOf: "t-1" });
  });

  it("Try again on a live turn that failed after meta keeps that turn's index and retries its trace (U-2)", () => {
    const one = run([
      { type: "convStart", userText: "q", answerLanguage: "auto" },
      { type: "convMeta", meta: { trace_id: "t-0", conversation_id: "c", turn_index: 0 } },
      { type: "convFinal", final: final({ turn_index: 0 }) },
      { type: "convStart", userText: "more", answerLanguage: "auto" },
      { type: "convMeta", meta: { trace_id: "t-1", conversation_id: "c", turn_index: 1 } },
      { type: "convError", detail: "stream dropped" },
    ]);
    const again = convReducer(one, {
      type: "convStart",
      userText: "more",
      answerLanguage: "auto",
      retryOf: "t-1",
    });
    expect(again.running).toMatchObject({
      followUp: true,
      turnIndex: 1,
      retryOf: "t-1",
      error: null,
    });
    expect(again.turns).toHaveLength(1);
  });

  it("asking on a loaded pre-0063 trace starts a fresh thread with its own sources (U-1)", () => {
    const loaded = convReducer(initialConvState, {
      type: "convLoadedTrace",
      turn: {
        ...run([
          { type: "convStart", userText: "old", answerLanguage: "auto" },
          { type: "convMeta", meta: { trace_id: "t-old" } },
          { type: "convFinal", final: final() },
        ]).turns[0],
      },
    });
    expect(loaded.turns).toHaveLength(1);
    expect(loaded.conversation?.conversationId).toBeNull();
    const started = convReducer(loaded, {
      type: "convStart",
      userText: "new",
      answerLanguage: "auto",
    });
    expect(started.turns).toHaveLength(0);
    expect(started.conversation?.sources).toEqual({});
    expect(started.running).toMatchObject({ followUp: false, turnIndex: null, retryOf: null });
    const done = run(
      [
        { type: "convMeta", meta: { trace_id: "t-new", conversation_id: "c-new", turn_index: 0 } },
        {
          type: "convFinal",
          final: final({
            turn_index: 0,
            citations: [{ ...cite(1), ref_id: "NEW" }],
            sources_added: [{ cite_n: 1, ...cite(1), ref_id: "NEW" }],
          }),
        },
      ],
      started,
    );
    expect(done.turns.map((t) => t.traceId)).toEqual(["t-new"]);
    expect(Object.keys(done.conversation!.sources)).toEqual(["1"]);
    expect(done.conversation!.sources[1].citation).toMatchObject({ ref_id: "NEW" });
  });

  it("an error keeps the thread and the failed run (so it can be tried again); a late final is ignored", () => {
    const s = run(
      [
        { type: "convStart", userText: "next?", answerLanguage: "auto" },
        { type: "convError", detail: "HTTP 500" },
        { type: "convFinal", final: final({ turn_index: 1 }) },
      ],
      firstTurn(),
    );
    expect(s.turns).toHaveLength(1);
    expect(s.running?.error).toBe("HTTP 500");
    expect(s.running?.steps.some((x) => x.status === "failed")).toBe(true);
    // A new start after an error is allowed (Try again).
    const again = convReducer(s, { type: "convStart", userText: "next?", answerLanguage: "auto" });
    expect(again.running?.error).toBeNull();
  });

  it("a second start while a turn runs is refused (one running turn per conversation)", () => {
    const s = run([{ type: "convStart", userText: "a", answerLanguage: "auto" }]);
    expect(convReducer(s, { type: "convStart", userText: "b", answerLanguage: "auto" })).toBe(s);
  });

  it("Cancel drops the running turn only; a late final after it changes nothing", () => {
    const s = run(
      [
        { type: "convStart", userText: "next?", answerLanguage: "auto" },
        { type: "convCancel" },
        { type: "convFinal", final: final({ turn_index: 1 }) },
      ],
      firstTurn(),
    );
    expect(s.running).toBeNull();
    expect(s.turns).toHaveLength(1);
  });

  it("a reshape reading drops the pending Searching step; a server-side fallback that searches re-inserts it", () => {
    const s = run(
      [
        { type: "convStart", userText: "as a table", answerLanguage: "auto", now: 1 },
        { type: "convMeta", meta: { trace_id: "t-1", turn_index: 1 } },
        {
          type: "convInterpretation",
          interpretation: { ...READING, kind: "reshape", focus_cites: [] },
        },
      ],
      firstTurn(),
    );
    expect(s.running?.steps.map((x) => x.key)).not.toContain("retrieving");
    // reshape_without_sources: the server runs the turn as new_aspect and reports retrieving after all
    const after = convReducer(s, { type: "convProgress", stage: "retrieving", now: 2 });
    expect(after.running?.steps.find((x) => x.key === "retrieving")).toMatchObject({
      status: "active",
      label: "Searching",
    });
    expect(after.running?.steps.find((x) => x.key === "interpreting")?.status).toBe("done");
  });

  it("writing_section frames carry section k of n", () => {
    const s = run([
      { type: "convStart", userText: "", answerLanguage: "auto", action: "consolidate" },
      { type: "convProgress", stage: "outlining" },
      { type: "convProgress", stage: "writing_section", section: 2, of: 5 },
    ]);
    expect(s.running?.section).toEqual({ k: 2, of: 5 });
    expect(s.running?.steps.find((x) => x.key === "outlining")?.label).toBe("Outlining");
  });

  it("New conversation resets everything", () => {
    expect(convReducer(firstTurn(), { type: "convReset" })).toEqual(initialConvState);
  });
});

const storedTurn = (over: Partial<ConversationTurn> = {}): ConversationTurn => ({
  trace_id: "t-0",
  turn_index: 0,
  attempt: 1,
  turn_kind: "initial",
  user_text: "Q0",
  standalone_query: null,
  interpretation: null,
  finished_at: "2026-11-07T10:00:00Z",
  turn_error: null,
  interrupted: false,
  answer: {
    answer_id: "a-0",
    markdown: "A0 [1].",
    status: "confirmed",
    answer_language: "en",
    answer_language_requested: "auto",
    created_at: "2026-11-07T10:00:00Z",
    composer_version: "v",
    coverage: null,
    citations: [cite(1)],
    citations_reason: "persisted",
    tensions_rendered: [],
    post_check: null,
  },
  attempts: 1,
  ...over,
});

const DETAIL: ConversationDetail = {
  conversation: {
    conversation_id: "c-1",
    title: "Pump",
    answer_language: "ru",
    starred: true,
    archived: false,
    created_at: "2026-11-07T10:00:00Z",
    updated_at: "2026-11-07T10:05:00Z",
  },
  kb_changed: true,
  sources: [
    {
      cite_n: 1,
      kind: "chunk",
      ref_id: "chunk-1",
      rev: null,
      first_trace_id: "t-0",
      available: true,
      payload: cite(1),
    },
    {
      cite_n: 4,
      kind: "chunk",
      ref_id: "chunk-4",
      rev: null,
      first_trace_id: null,
      available: false,
      payload: { ...cite(9), cite_id: 9 },
    },
  ],
  turns: [
    storedTurn({
      trace_id: "t-1",
      turn_index: 1,
      turn_kind: "reshape",
      user_text: "shorter",
      interpretation: { ...READING, kind: "reshape", focus_cites: [] },
      answer: null,
      turn_error: "composer failed",
    }),
    storedTurn(),
  ],
};

describe("convReducer — resume from stored rows (re-render, never re-run)", () => {
  it("loads conversation, global sources and turns in turn order", () => {
    const s = run([
      { type: "convLoad", conversationId: "c-1" },
      { type: "convLoaded", detail: DETAIL },
    ]);
    expect(s.load).toBe("ready");
    expect(s.conversation).toMatchObject({
      conversationId: "c-1",
      title: "Pump",
      answerLanguage: "ru",
      starred: true,
      kbChanged: true,
    });
    expect(s.turns.map((t) => t.turnIndex)).toEqual([0, 1]);
    expect(s.turns[1]).toMatchObject({ kind: "reshape", turnError: "composer failed" });
    // The stored payload's own cite_id never wins over the global number.
    expect(s.conversation!.sources[4].citation.cite_id).toBe(4);
    expect(s.conversation!.sources[4].available).toBe(false);
  });

  it("an interrupted turn carries no error text but is not answered", () => {
    const s = run([
      {
        type: "convLoaded",
        detail: { ...DETAIL, turns: [storedTurn({ answer: null, interrupted: true })] },
      },
    ]);
    expect(s.turns[0]).toMatchObject({ interrupted: true, turnError: null });
  });

  it("convPatched updates the shown conversation and ignores another conversation's reply", () => {
    const s = run([{ type: "convLoaded", detail: DETAIL }]);
    const renamed = convReducer(s, {
      type: "convPatched",
      conversation: { ...DETAIL.conversation, title: "Renamed", starred: false },
    });
    expect(renamed.conversation).toMatchObject({ title: "Renamed", starred: false });
    const other = convReducer(s, {
      type: "convPatched",
      conversation: { ...DETAIL.conversation, conversation_id: "c-2", title: "Nope" },
    });
    expect(other).toBe(s);
  });

  it("a load error leaves an empty thread with the reason", () => {
    const s = run([{ type: "convLoadError", detail: "No conversation" }]);
    expect(s).toMatchObject({ load: "error", loadError: "No conversation", turns: [] });
  });
});

describe("helpers", () => {
  it("defaultTitle collapses whitespace and cuts at 80 code points", () => {
    expect(defaultTitle("  a\n b  ")).toBe("a b");
    const long = "я".repeat(100);
    const t = defaultTitle(long);
    expect(Array.from(t)).toHaveLength(80);
    expect(t.endsWith("…")).toBe(true);
  });

  it("sourceCitation stamps the global number and drops cite_n", () => {
    const c = sourceCitation(7, { cite_n: 7, cite_id: 2, kind: "chunk", ref_id: "x" });
    expect(c.cite_id).toBe(7);
    expect("cite_n" in c).toBe(false);
  });
});

describe("convReducer — topic-switch notice (R-141-21, API-CONTRACT v1.4 §8)", () => {
  const NOTICE = { kind: "topic_switch" as const, message: "New topic.", language: "en" };
  const followUp = () =>
    run(
      [
        { type: "convStart", userText: "parental leave?", answerLanguage: "auto", now: 20 },
        { type: "convMeta", meta: { trace_id: "t-1", conversation_id: "c-1", turn_index: 1 } },
      ],
      firstTurn(),
    );

  it("convNotice puts the notice on the running turn; the final keeps it on the turn", () => {
    const s = run([{ type: "convNotice", notice: NOTICE }], followUp());
    expect(s.running?.notice).toEqual(NOTICE);
    const done = run(
      [{ type: "convFinal", final: final({ turn_index: 1, turn_kind: "new_aspect" }), now: 30 }],
      s,
    );
    expect(done.turns.find((t) => t.turnIndex === 1)?.notice).toEqual(NOTICE);
  });

  it("the final's own notice wins; a turn with neither has none", () => {
    const viaFinal = run(
      [{ type: "convFinal", final: final({ turn_index: 1, notice: NOTICE }), now: 30 }],
      followUp(),
    );
    expect(viaFinal.turns[1].notice).toEqual(NOTICE);
    const none = run([{ type: "convFinal", final: final({ turn_index: 1 }), now: 30 }], followUp());
    expect(none.turns[1].notice).toBeNull();
    expect(firstTurn().turns[0].notice).toBeNull();
  });

  it("a notice with no running turn, or of an unknown kind, changes nothing", () => {
    const idle = firstTurn();
    expect(run([{ type: "convNotice", notice: NOTICE }], idle)).toBe(idle);
    const s = followUp();
    const odd = { kind: "other", message: "x" } as unknown as typeof NOTICE;
    expect(run([{ type: "convNotice", notice: odd }], s)).toBe(s);
  });

  it("stored: the record's notice, else the fallback when topic_switch is true, else none", () => {
    const base = { ...READING, kind: "new_aspect" as const };
    expect(noticeFromStored({ ...base, topic_switch: true, notice: NOTICE })).toEqual(NOTICE);
    expect(noticeFromStored({ ...base, topic_switch: true })).toEqual({
      kind: "topic_switch",
      message: TOPIC_SWITCH_FALLBACK,
    });
    expect(noticeFromStored({ ...base, topic_switch: false })).toBeNull();
    expect(noticeFromStored(base)).toBeNull(); // a pre-v1.4 turn
    expect(noticeFromStored(null)).toBeNull();
    const stored: ConversationTurn = {
      trace_id: "t-1",
      turn_index: 1,
      attempt: 1,
      turn_kind: "new_aspect",
      user_text: "parental leave?",
      standalone_query: "parental leave policy",
      interpretation: { ...base, topic_switch: true, notice: NOTICE },
      finished_at: "2026-11-08T10:00:00Z",
      turn_error: null,
      interrupted: false,
      answer: null,
      attempts: 1,
    };
    expect(convTurnFromStored(stored).notice).toEqual(NOTICE);
  });
});

describe("convReducer — a source's display title follows the latest delivery (R-147-197)", () => {
  const titled = (n: number, t?: string): Citation =>
    t ? { ...cite(n), display_title: t } : cite(n);
  const twoTurns = (first?: string, second?: string) =>
    run([
      { type: "convStart", userText: "Q0", answerLanguage: "auto", now: 0 },
      {
        type: "convFinal",
        final: final({ citations: [titled(1, first), titled(2, first)], sources_added: [] }),
        now: 1,
      },
      { type: "convStart", userText: "Q1", answerLanguage: "auto", now: 2 },
      {
        type: "convFinal",
        final: final({
          citations: [{ ...titled(1, second), title: "CHANGED" } as Citation],
          sources_added: [],
          turn_index: 1,
        }),
        now: 3,
      },
    ]);

  it.each([
    ["on to off", "T", undefined],
    ["off to on", undefined, "T"],
    ["renamed", "T", "U"],
  ])("%s: refreshed or cleared; the stored payload stays the first one", (_name, first, second) => {
    const s = twoTurns(first, second);
    const at = s.conversation!.sources;
    expect(at[1].citation).toEqual(titled(1, second)); // "Doc 1", not "CHANGED"
    expect(at[2].citation).toEqual(titled(2, first)); // not delivered again: as it was
    // the earlier turn's own citations (its picture captions) say the same
    expect(s.turns[0].citations).toEqual([titled(1, second), titled(2, first)]);
  });
});
