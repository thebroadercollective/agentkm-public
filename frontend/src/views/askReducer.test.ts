import { describe, expect, it } from "vitest";

import type { AskFinal } from "../api/types";
import { type AskAction, type AskState, askReducer, initialAskState } from "./askReducer";

const FINAL_BASE: AskFinal = {
  answer_id: "ans-1",
  status: "confirmed",
  markdown: "Final answer. [1]",
  citations: [
    {
      cite_id: 1,
      chunk_id: "c1",
      doc_id: "d1",
      doc_title: "Doc One",
      page: null,
      char_start: 0,
      char_end: 10,
      visual: false,
    },
  ],
  query_language: "en",
};

function run(actions: AskAction[], from: AskState = initialAskState): AskState {
  return actions.reduce(askReducer, from);
}

const statuses = (s: AskState) => Object.fromEntries(s.steps.map((x) => [x.key, x.status]));

describe("askReducer", () => {
  // replaces "start resets state and enters streaming"
  it("start resets state, enters running and starts the Searching step", () => {
    const dirty = { ...initialAskState, error: "x", draftChars: 9 };
    const s = askReducer(dirty, { type: "start", query: "q", answerLanguage: "ru", now: 1 });
    expect(s.phase).toBe("running");
    expect(s.query).toBe("q");
    expect(s.answerLanguage).toBe("ru");
    expect(s.error).toBeNull();
    expect(s.draftChars).toBe(0);
    expect(statuses(s)).toEqual({
      retrieving: "active",
      reasoning: "pending",
      writing: "pending",
      checking: "pending",
      done: "pending",
    });
  });

  // replaces "tokens accumulate into draft markdown" (OI-777: the draft text is never kept)
  it("tokens advance a character count and the Writing step, and keep no draft text", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "token", delta: "Hello ", now: 5 },
      { type: "token", delta: "мир 世界", now: 6 },
    ]);
    expect(s.draftChars).toBe(12);
    expect(statuses(s).writing).toBe("active");
    expect(JSON.stringify(s)).not.toContain("Hello");
    expect(s.turn).toBeNull();
  });

  // replaces "progress records the latest stage and start/final clear it"
  it("walks the full backend sequence in order", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "progress", stage: "retrieving", now: 0 },
      { type: "meta", traceId: "t-1" },
      { type: "progress", stage: "composing", now: 2 },
      { type: "progress", stage: "reasoning", reasoningChars: 120, now: 3 },
      { type: "token", delta: "x", now: 8 },
      { type: "progress", stage: "checking", now: 9 },
    ]);
    expect(s.traceId).toBe("t-1");
    expect(statuses(s)).toEqual({
      retrieving: "done",
      reasoning: "done",
      writing: "done",
      checking: "active",
      done: "pending",
    });
    const done = askReducer(s, { type: "final", final: FINAL_BASE, now: 10 });
    expect(done.phase).toBe("done");
    expect(done.steps.every((x) => x.status === "done")).toBe(true);
  });

  // replaces "reasoning progress records the trace count and the first token ends the window (OI-404)"
  it("records the reasoning count and the first token closes the Reasoning step", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "progress", stage: "reasoning", reasoningChars: 10, now: 1 },
      { type: "progress", stage: "reasoning", reasoningChars: 250, now: 2 },
    ]);
    expect(s.reasoningChars).toBe(250);
    expect(statuses(s).reasoning).toBe("active");
    const w = askReducer(s, { type: "token", delta: "a", now: 3 });
    expect(statuses(w).reasoning).toBe("done");
    expect(statuses(w).writing).toBe("active");
  });

  // replaces "a progress frame without a count keeps the last count"
  it("a progress frame without a count keeps the last count", () => {
    const s = run([
      { type: "start", query: "q" },
      { type: "progress", stage: "reasoning", reasoningChars: 42 },
      { type: "progress", stage: "reasoning" },
    ]);
    expect(s.reasoningChars).toBe(42);
  });

  it("missing stages are marked skipped once a later stage starts (point path, no progress frames)", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "token", delta: "a", now: 1 },
    ]);
    expect(statuses(s)).toMatchObject({
      retrieving: "done",
      reasoning: "skipped",
      writing: "active",
    });
  });

  it("inserts Revising after the active step when the draft is regenerated", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "token", delta: "a", now: 1 },
      { type: "progress", stage: "revising", now: 2 },
      { type: "progress", stage: "checking", now: 3 },
    ]);
    expect(s.steps.map((x) => x.key)).toEqual([
      "retrieving",
      "reasoning",
      "writing",
      "revising",
      "checking",
      "done",
    ]);
    expect(statuses(s)).toMatchObject({ writing: "done", revising: "done", checking: "active" });
  });

  it("shows an unknown stage as-is (open vocabulary) without crashing", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "progress", stage: "cross_checking", now: 1 },
    ]);
    const step = s.steps.find((x) => x.key === "cross_checking");
    expect(step?.label).toBe("Cross checking");
    expect(step?.status).toBe("active");
  });

  it("never moves backwards onto a finished step", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "progress", stage: "checking", now: 1 },
      { type: "progress", stage: "retrieving", now: 2 },
    ]);
    expect(statuses(s)).toMatchObject({ retrieving: "done", checking: "active" });
  });

  it("meta records the trace id", () => {
    const s = run([
      { type: "start", query: "q" },
      { type: "meta", traceId: "t-1" },
    ]);
    expect(s.traceId).toBe("t-1");
  });

  // replaces "final(confirmed) keeps content, no notice" / "final(replaced) ... notice" / "final(flagged) ..."
  for (const status of ["confirmed", "replaced", "flagged", "appended"] as const) {
    it(`final(${status}) builds the turn from the final markdown with no user notice (OI-778)`, () => {
      const s = run([
        { type: "start", query: "what?" },
        { type: "meta", traceId: "t-9" },
        { type: "token", delta: "draft words" },
        { type: "final", final: { ...FINAL_BASE, status, markdown: "Verified. [1]" } },
      ]);
      expect(s.turn?.markdown).toBe("Verified. [1]");
      expect(s.turn?.status).toBe(status);
      expect(s.turn?.query).toBe("what?");
      expect(s.turn?.traceId).toBe("t-9");
      expect(s.turn?.citations).toHaveLength(1);
      expect(s.turn?.origin).toBe("live");
      expect(s).not.toHaveProperty("notice");
    });
  }

  // replaces "error enters error phase and keeps the trace id" and "error clears the streaming stage"
  it("error enters the error phase, keeps the trace id and fails the active step", () => {
    const s = run([
      { type: "start", query: "q", now: 0 },
      { type: "meta", traceId: "t-2" },
      { type: "token", delta: "partial", now: 1 },
      { type: "error", detail: "boom", now: 2 },
    ]);
    expect(s.phase).toBe("error");
    expect(s.error).toBe("boom");
    expect(s.traceId).toBe("t-2");
    expect(statuses(s).writing).toBe("failed");
    expect(s.turn).toBeNull();
  });

  it("ignores progress and token frames outside a running ask", () => {
    const s = askReducer(initialAskState, { type: "token", delta: "x" });
    expect(s).toBe(initialAskState);
  });

  it("load / loaded / loadError drive a stored answer (OI-783)", () => {
    const loading = askReducer(initialAskState, { type: "load", traceId: "t-3" });
    expect(loading.phase).toBe("loading");
    const turn = {
      traceId: "t-3",
      query: "stored q",
      markdown: "A [1]",
      status: "confirmed" as const,
      citations: null,
      citationsReason: "not_reconstructible" as const,
      answerLanguage: "en",
      createdAt: null,
      origin: "stored" as const,
    };
    const loaded = askReducer(loading, { type: "loaded", turn });
    expect(loaded.phase).toBe("done");
    expect(loaded.query).toBe("stored q");
    expect(loaded.turn).toBe(turn);
    const failed = askReducer(loading, { type: "loadError", traceId: "t-3", detail: "nope" });
    expect(failed.phase).toBe("error");
    expect(failed.error).toBe("nope");
  });

  it("reset returns to idle and keeps the chosen answer language", () => {
    const s = run([{ type: "start", query: "q", answerLanguage: "zh" }, { type: "reset" }]);
    expect(s.phase).toBe("idle");
    expect(s.answerLanguage).toBe("zh");
  });
});

// Session 138 lane L-FIX (frontend review m1): a cancelled ask's late events are ignored.
describe("askReducer — phase guard (review m1)", () => {
  it("ignores a final or an error that arrives after a reset", () => {
    const reset = run([{ type: "start", query: "q" }, { type: "reset" }]);
    expect(run([{ type: "final", final: FINAL_BASE }], reset)).toEqual(reset);
    expect(run([{ type: "error", detail: "late" }], reset)).toEqual(reset);
  });

  it("ignores a late final while a stored answer is shown", () => {
    const loaded = run([{ type: "load", traceId: "t" }]);
    expect(run([{ type: "final", final: FINAL_BASE }], loaded).phase).toBe("loading");
  });
});
