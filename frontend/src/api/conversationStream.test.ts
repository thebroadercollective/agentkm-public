// Session 141 lane UIWIRE: the conversation SSE stream exactly as API-CONTRACT v1.1 §2 specifies it, through the REAL
// askStream parser (fetch mocked with a byte stream) into the REAL conversation reducer — the seam the TURN lane's
// backend must meet. Event order: meta -> progress interpreting -> interpretation -> progress retrieving -> token* ->
// progress checking -> final (follow-up); consolidate: meta -> outlining -> writing_section k of n -> checking -> final.
import { describe, expect, it, vi } from "vitest";

import {
  type ConvAction,
  type ConvState,
  convReducer,
  initialConvState,
} from "../views/askReducer";
import { askStream } from "./sse";
import type { AskRequestBody, ConversationDetail } from "./types";

function frame(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

function sseFetch(frames: string[]) {
  const encoder = new TextEncoder();
  return vi.fn(async () => {
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        // Split one frame across two chunks: the parser must not care where the bytes break.
        const all = frames.join("");
        const cut = Math.floor(all.length / 2);
        c.enqueue(encoder.encode(all.slice(0, cut)));
        c.enqueue(encoder.encode(all.slice(cut)));
        c.close();
      },
    });
    return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
  });
}

const chunkPayload = (n: number) => ({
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

const pagePayload = (n: number, rev: number) => ({
  cite_id: n,
  kind: "page",
  ref_id: `page-${n}`,
  title: `Page ${n}`,
  page_kind: "entity",
  source_type: null,
  language: "en",
  page: null,
  visual: false,
  rev,
});

const LOADED: ConversationDetail = {
  conversation: {
    conversation_id: "c-1",
    title: "Pump",
    answer_language: null,
    starred: false,
    archived: false,
    created_at: "2026-11-07T10:00:00Z",
    updated_at: "2026-11-07T10:00:00Z",
  },
  kb_changed: false,
  sources: [1, 2].map((n) => ({
    cite_n: n,
    kind: "chunk" as const,
    ref_id: `chunk-${n}`,
    rev: null,
    first_trace_id: "t-0",
    available: true,
    payload: chunkPayload(n),
  })),
  turns: [
    {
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
      attempts: 1,
      answer: {
        answer_id: "a-0",
        markdown: "A0 [1].",
        status: "confirmed",
        answer_language: "en",
        answer_language_requested: "auto",
        created_at: "2026-11-07T10:00:00Z",
        composer_version: "v",
        coverage: null,
        citations: [chunkPayload(1), chunkPayload(2)] as never,
        citations_reason: "persisted",
        tensions_rendered: [],
        post_check: null,
      },
    },
  ],
};

/** Drive one real stream into the reducer; record the state after every dispatched action. */
async function drive(
  start: ConvState,
  startAction: ConvAction,
  body: AskRequestBody,
  frames: string[],
) {
  let state = convReducer(start, startAction);
  const seen: { action: string; state: ConvState }[] = [];
  const dispatch = (a: ConvAction) => {
    state = convReducer(state, a);
    seen.push({ action: a.type, state });
  };
  const f = sseFetch(frames);
  await askStream(
    body,
    {
      onMeta: (m) => dispatch({ type: "convMeta", meta: m }),
      onProgress: (p) => {
        const sec = p as { section?: unknown; of?: unknown };
        dispatch({
          type: "convProgress",
          stage: p.stage,
          reasoningChars: p.reasoning_chars,
          section: typeof sec.section === "number" ? sec.section : undefined,
          of: typeof sec.of === "number" ? sec.of : undefined,
        });
      },
      onInterpretation: (i) => dispatch({ type: "convInterpretation", interpretation: i }),
      onNotice: (n) => dispatch({ type: "convNotice", notice: n }),
      onTopicSwitchChoice: (c) => dispatch({ type: "convChoice", notice: c.notice }),
      onTitle: (t) =>
        dispatch({ type: "convTitle", conversationId: t.conversation_id, title: t.title }),
      onToken: (t) => dispatch({ type: "convToken", delta: t.delta }),
      onFinal: (fin) => dispatch({ type: "convFinal", final: fin }),
      onError: (e) => dispatch({ type: "convError", detail: e.detail }),
    },
    f as unknown as typeof fetch,
  );
  const sent = JSON.parse((f.mock.calls[0] as unknown as [string, RequestInit])[1].body as string);
  return { state, seen, sent };
}

describe("API-CONTRACT v1.1 §2 conversation stream -> reducer", () => {
  it("a follow-up: the reading arrives before retrieving, the final carries global numbers + sources_added", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    const { state, seen, sent } = await drive(
      loaded,
      { type: "convStart", userText: "and [2]?", answerLanguage: "auto" },
      { query: "and [2]?", answer_language: "auto", conversation_id: "c-1" },
      [
        frame("meta", { trace_id: "t-1", conversation_id: "c-1", turn_index: 1, attempt: 1 }),
        frame("progress", { stage: "interpreting" }),
        frame("interpretation", {
          kind: "drilldown",
          standalone_query: "pump seal interval",
          focus_cites: [2],
          focus_turn: 0,
          correction: false,
          degraded: false,
        }),
        frame("progress", { stage: "retrieving" }),
        frame("token", { delta: "draft" }),
        frame("progress", { stage: "checking" }),
        frame("final", {
          answer_id: "a-1",
          status: "confirmed",
          markdown: "Yearly [3]; see [2].",
          citations: [chunkPayload(2), pagePayload(3, 4)],
          query_language: "en",
          conversation_id: "c-1",
          turn_index: 1,
          attempt: 1,
          turn_kind: "drilldown",
          sources_added: [{ cite_n: 3, ...pagePayload(3, 4) }],
        }),
      ],
    );
    // The request is the contract's: an existing conversation's turn states its language ("auto" included).
    expect(sent).toEqual({ query: "and [2]?", answer_language: "auto", conversation_id: "c-1" });
    expect(seen.map((s) => s.action)).toEqual([
      "convMeta",
      "convProgress",
      "convInterpretation",
      "convProgress",
      "convToken",
      "convProgress",
      "convFinal",
    ]);
    // While running: the interpreter step is first and the reading is on the running turn before retrieving.
    const atInterp = seen[2].state.running!;
    expect(atInterp.steps[0].key).toBe("interpreting");
    expect(atInterp.reading?.standalone_query).toBe("pump seal interval");
    expect(atInterp.steps.find((s) => s.key === "retrieving")?.status).toBe("pending");
    // After final: two turns, the new one a drill-down with its reading; [3] is a page at revision 4.
    expect(state.running).toBeNull();
    expect(state.turns.map((t) => [t.turnIndex, t.kind])).toEqual([
      [0, "initial"],
      [1, "drilldown"],
    ]);
    expect(state.turns[1].reading?.focus_cites).toEqual([2]);
    expect(Object.keys(state.conversation!.sources).map(Number)).toEqual([1, 2, 3]);
    expect(state.conversation!.sources[3].rev).toBe(4);
    expect(state.conversation!.sources[3].citation.cite_id).toBe(3);
    // [2] was numbered by turn 0 and keeps its stored entry (never overwritten).
    expect(state.conversation!.sources[2].firstTraceId).toBe("t-0");
  });

  it("consolidate: query '' + action, outline then 'section k of n' progress, a consolidated turn", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    const { state, seen, sent } = await drive(
      loaded,
      { type: "convStart", userText: "", answerLanguage: "auto", action: "consolidate" },
      { query: "", answer_language: "auto", conversation_id: "c-1", action: "consolidate" },
      [
        frame("meta", { trace_id: "t-2", conversation_id: "c-1", turn_index: 1, attempt: 1 }),
        frame("progress", { stage: "outlining" }),
        frame("progress", { stage: "writing_section", section: 1, of: 3 }),
        frame("progress", { stage: "writing_section", section: 2, of: 3 }),
        frame("progress", { stage: "checking" }),
        frame("final", {
          answer_id: "a-2",
          status: "confirmed",
          markdown: "## Rating\n\n16 bar [1].",
          citations: [chunkPayload(1)],
          query_language: "en",
          conversation_id: "c-1",
          turn_index: 1,
          attempt: 1,
          turn_kind: "consolidated",
          sources_added: [],
        }),
      ],
    );
    expect(sent).toEqual({
      query: "",
      answer_language: "auto",
      conversation_id: "c-1",
      action: "consolidate",
    });
    // No interpreter and no search step on a consolidation.
    const first = seen[0].state.running!;
    expect(first.followUp).toBe(false);
    expect(first.steps.map((s) => s.key)).toEqual([
      "outlining",
      "writing_section",
      "checking",
      "done",
    ]);
    const atOutline = seen[1].state.running!;
    expect(atOutline.steps[0]).toMatchObject({ key: "outlining", status: "active" });
    const atSection2 = seen[3].state.running!;
    expect(atSection2.section).toEqual({ k: 2, of: 3 });
    expect(atSection2.steps.find((s) => s.key === "writing_section")?.status).toBe("active");
    expect(atSection2.steps.find((s) => s.key === "outlining")?.status).toBe("done");
    expect(state.turns[1].kind).toBe("consolidated");
    expect(state.turns[1].userText).toBe("");
  });

  it("a 422 (lever off server-side) and a 409 (turn still running) end the run with words, not a hang", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    for (const [status, detail, expected] of [
      [
        409,
        "a turn of this conversation is still running",
        "a turn of this conversation is still running",
      ],
      [422, "conversations are not enabled", "HTTP 422"],
    ] as const) {
      let state = convReducer(loaded, { type: "convStart", userText: "x", answerLanguage: "auto" });
      const f = vi.fn(
        async () =>
          new Response(JSON.stringify({ detail, trace_id: "t-9" }), {
            status,
            headers: { "Content-Type": "application/json" },
          }),
      );
      await askStream(
        { query: "x", conversation_id: "c-1" },
        { onError: (e) => (state = convReducer(state, { type: "convError", detail: e.detail })) },
        f as unknown as typeof fetch,
      );
      expect(state.running?.error).toBe(expected);
      expect(state.turns).toHaveLength(1); // the thread is kept
    }
  });
});

// Rehearsal F7 / F9 (lane REHFIX H6): the event ORDERS the live rehearsal recorded (rehearsal run-…/C1.http.jsonl,
// C6off-*.http.jsonl; event types and stages only, synthetic payloads here). The UI must not assume a `composing`
// frame on reshape / point-path turns, token events on a consolidation, or `meta` before `progress:retrieving`.
const finalFor = (turn_index: number, turn_kind: string, cites: number[] = [1]) =>
  frame("final", {
    answer_id: `a-${turn_index}`,
    status: "confirmed",
    markdown: cites.map((n) => `Fact [${n}].`).join(" "),
    citations: cites.map(chunkPayload),
    query_language: "en",
    conversation_id: "c-1",
    turn_index,
    attempt: 0,
    turn_kind,
    sources_added: [],
  });

const stateAt = (seen: { action: string; state: ConvState }[], i: number) => seen[i].state.running!;
const stepStatus = (r: ConvState["running"], key: string) =>
  r?.steps.find((s) => s.key === key)?.status;

describe("rehearsal event orders (F7, F9) -> reducer: no frame is assumed", () => {
  it("reshape: interpreting -> reading -> reasoning -> token -> checking -> final, no composing, no retrieving", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    const { state, seen } = await drive(
      loaded,
      { type: "convStart", userText: "as a short table", answerLanguage: "auto" },
      { query: "as a short table", answer_language: "auto", conversation_id: "c-1" },
      [
        frame("meta", { trace_id: "t-1", conversation_id: "c-1", turn_index: 1, attempt: 0 }),
        frame("progress", { stage: "interpreting" }),
        frame("interpretation", {
          kind: "reshape",
          standalone_query: "pump rating",
          focus_cites: [],
          focus_turn: 0,
          correction: false,
          degraded: false,
        }),
        frame("progress", { stage: "reasoning", reasoning_chars: 40 }),
        frame("progress", { stage: "reasoning", reasoning_chars: 90 }),
        frame("token", { delta: "| a | b |" }),
        frame("progress", { stage: "checking" }),
        finalFor(1, "reshape"),
      ],
    );
    // a reshape runs no search (DESIGN §6.3): once the reading says so, the Searching step is not shown at all
    // (a skipped "Searching" would read as an outage — retrieving is ALWAYS_RUN in the stepper)
    expect(stepStatus(stateAt(seen, 1), "retrieving")).toBe("pending");
    expect(stepStatus(stateAt(seen, 2), "retrieving")).toBeUndefined();
    const atReason = stateAt(seen, 3);
    expect(stepStatus(atReason, "reasoning")).toBe("active");
    expect(stepStatus(atReason, "interpreting")).toBe("done");
    const atCheck = stateAt(seen, 6);
    expect(atCheck.steps.filter((s) => s.status === "active").map((s) => s.key)).toEqual([
      "checking",
    ]);
    expect(stepStatus(atCheck, "writing")).toBe("done");
    expect(state.running).toBeNull();
    expect(state.turns.map((t) => [t.turnIndex, t.kind])).toEqual([
      [0, "initial"],
      [1, "reshape"],
    ]);
  });

  it("a point-path follow-up: retrieving -> token -> checking with no composing or reasoning frame", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    const { state, seen } = await drive(
      loaded,
      { type: "convStart", userText: "and the weight?", answerLanguage: "auto" },
      { query: "and the weight?", answer_language: "auto", conversation_id: "c-1" },
      [
        frame("meta", { trace_id: "t-1", conversation_id: "c-1", turn_index: 1, attempt: 0 }),
        frame("progress", { stage: "interpreting" }),
        frame("interpretation", {
          kind: "new_aspect",
          standalone_query: "pump weight",
          focus_cites: [],
          focus_turn: null,
          correction: false,
          degraded: false,
        }),
        frame("progress", { stage: "retrieving" }),
        frame("token", { delta: "120 kg" }),
        frame("progress", { stage: "checking" }),
        finalFor(1, "new_aspect", [3]),
      ],
    );
    const atToken = stateAt(seen, 4);
    expect(stepStatus(atToken, "retrieving")).toBe("done");
    expect(stepStatus(atToken, "reasoning")).toBe("skipped");
    expect(stepStatus(atToken, "writing")).toBe("active");
    expect(state.running).toBeNull();
    expect(state.turns[1]).toMatchObject({ turnIndex: 1, kind: "new_aspect", traceId: "t-1" });
  });

  it("a single-call consolidation: composing -> checking -> checking -> final with ZERO token events", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    const { state, seen } = await drive(
      loaded,
      { type: "convStart", userText: "", answerLanguage: "auto", action: "consolidate" },
      { query: "", answer_language: "auto", conversation_id: "c-1", action: "consolidate" },
      [
        frame("meta", { trace_id: "t-3", conversation_id: "c-1", turn_index: 1, attempt: 0 }),
        frame("progress", { stage: "composing" }),
        frame("progress", { stage: "checking" }),
        frame("progress", { stage: "checking" }),
        finalFor(1, "consolidated", [1, 2]),
      ],
    );
    expect(seen.map((s) => s.action)).not.toContain("convToken");
    const atCompose = stateAt(seen, 1);
    expect(atCompose.steps.filter((s) => s.status === "active").map((s) => s.key)).toEqual([
      "reasoning",
    ]);
    const atCheck = stateAt(seen, 3);
    expect(atCheck.draftChars).toBe(0);
    expect(stepStatus(atCheck, "outlining")).toBe("skipped");
    expect(stepStatus(atCheck, "writing_section")).toBe("skipped");
    expect(stepStatus(atCheck, "checking")).toBe("active");
    expect(state.running).toBeNull();
    expect(state.turns[1]).toMatchObject({ kind: "consolidated", markdown: "Fact [1]. Fact [2]." });
  });

  it("progress:retrieving BEFORE meta (today's single-shot order) still lands the turn with meta's trace id", async () => {
    const { state, seen } = await drive(
      initialConvState,
      { type: "convStart", userText: "pump rating?", answerLanguage: "auto" },
      { query: "pump rating?", answer_language: "auto" },
      [
        frame("progress", { stage: "retrieving" }),
        frame("meta", { trace_id: "t-0", conversation_id: "c-1", turn_index: 0, attempt: 0 }),
        frame("progress", { stage: "composing" }),
        frame("progress", { stage: "reasoning", reasoning_chars: 10 }),
        frame("token", { delta: "x" }),
        frame("progress", { stage: "checking" }),
        frame("progress", { stage: "revising" }),
        finalFor(0, "initial"),
      ],
    );
    expect(seen.map((s) => s.action).slice(0, 2)).toEqual(["convProgress", "convMeta"]);
    const atMeta = stateAt(seen, 1);
    expect(atMeta.traceId).toBe("t-0");
    expect(stepStatus(atMeta, "retrieving")).toBe("active");
    expect(state.running).toBeNull();
    expect(state.conversation?.conversationId).toBe("c-1");
    expect(state.turns).toHaveLength(1);
    expect(state.turns[0]).toMatchObject({ turnIndex: 0, traceId: "t-0", kind: "initial" });
  });
});

describe("API-CONTRACT v1.4 §8 topic-switch notice -> reducer (R-141-21)", () => {
  it("the notice frame lands on the running turn after the reading, and the final keeps it on the turn", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    const notice = {
      kind: "topic_switch",
      message: "New topic: start a new chat.",
      language: "en",
    };
    const { state, seen } = await drive(
      loaded,
      { type: "convStart", userText: "parental leave?", answerLanguage: "auto" },
      { query: "parental leave?", answer_language: "auto", conversation_id: "c-1" },
      [
        frame("meta", { trace_id: "t-1", conversation_id: "c-1", turn_index: 1, attempt: 1 }),
        frame("progress", { stage: "interpreting" }),
        frame("interpretation", {
          kind: "new_aspect",
          standalone_query: "parental leave policy",
          focus_cites: [],
          focus_turn: null,
          correction: false,
          degraded: false,
        }),
        frame("notice", notice),
        frame("progress", { stage: "retrieving" }),
        frame("final", {
          answer_id: "a-1",
          status: "confirmed",
          markdown: "Twelve weeks [3].",
          citations: [chunkPayload(3)],
          query_language: "en",
          conversation_id: "c-1",
          turn_index: 1,
          attempt: 1,
          turn_kind: "new_aspect",
          sources_added: [{ cite_n: 3, ...chunkPayload(3) }],
          notice,
        }),
      ],
    );
    expect(seen.map((s) => s.action)).toEqual([
      "convMeta",
      "convProgress",
      "convInterpretation",
      "convNotice",
      "convProgress",
      "convFinal",
    ]);
    expect(seen[3].state.running?.notice).toEqual(notice);
    const t1 = state.turns.find((t) => t.turnIndex === 1);
    expect(t1?.notice).toEqual(notice);
    expect(t1?.markdown).toBe("Twelve weeks [3].");
  });

  it("R-141-25: a paused topic switch ends with the choice; nothing becomes a turn; a new question may replace it", async () => {
    const loaded = convReducer(initialConvState, { type: "convLoaded", detail: LOADED });
    const notice = { kind: "topic_switch" as const, message: "New topic.", language: "en" };
    const { state, seen } = await drive(
      loaded,
      { type: "convStart", userText: "parental leave?", answerLanguage: "auto" },
      { query: "parental leave?", answer_language: "auto", conversation_id: "c-1" },
      [
        frame("meta", { trace_id: "t-9", conversation_id: "c-1", turn_index: 1, attempt: 0 }),
        frame("progress", { stage: "interpreting" }),
        frame("notice", notice),
        frame("topic_switch_choice", {
          conversation_id: "c-1",
          turn_index: 1,
          query: "parental leave?",
          notice,
          choices: ["continue", "new_chat"],
        }),
      ],
    );
    expect(seen.map((x) => x.action)).toEqual([
      "convMeta",
      "convProgress",
      "convNotice",
      "convChoice",
    ]);
    expect(state.running?.awaitingChoice).toBe(true);
    expect(state.running?.error).toBeNull();
    expect(state.running?.steps.some((st) => st.status === "active")).toBe(false);
    expect(state.turns.map((t) => t.turnIndex)).toEqual(LOADED.turns.map((t) => t.turn_index));
    const again = convReducer(state, {
      type: "convStart",
      userText: "parental leave?",
      answerLanguage: "auto",
    });
    expect(again.running?.awaitingChoice).toBeFalsy();
    expect(again.running?.followUp).toBe(true);
  });

  it("R-141-26: a title frame after final renames the conversation; another conversation's is ignored", async () => {
    const { state } = await drive(
      initialConvState,
      { type: "convStart", userText: "Tell me about the pump", answerLanguage: "auto" },
      { query: "Tell me about the pump", answer_language: "auto" },
      [
        frame("meta", { trace_id: "t-1", conversation_id: "c-9", turn_index: 0, attempt: 0 }),
        frame("final", {
          answer_id: "a-1",
          status: "confirmed",
          markdown: "Rated 16 bar [1].",
          citations: [chunkPayload(1)],
          query_language: "en",
          conversation_id: "c-9",
          turn_index: 0,
          attempt: 0,
          turn_kind: "initial",
          sources_added: [{ cite_n: 1, ...chunkPayload(1) }],
        }),
        frame("title", { conversation_id: "c-9", title: "The P-1 Pump" }),
      ],
    );
    expect(state.conversation?.title).toBe("The P-1 Pump");
    const other = convReducer(state, { type: "convTitle", conversationId: "c-x", title: "Nope" });
    expect(other.conversation?.title).toBe("The P-1 Pump");
  });
});
