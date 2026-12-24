import { describe, expect, it } from "vitest";

import { initialReviewNav, keyToIntent, reviewNavReducer } from "./reviewReducer";

describe("reviewNavReducer", () => {
  it("navigate clamps to [0, count-1]", () => {
    let s = { cursor: 0, selected: [] as string[] };
    s = reviewNavReducer(s, { type: "navigate", delta: -1, count: 3 });
    expect(s.cursor).toBe(0); // clamped at top
    s = reviewNavReducer(s, { type: "navigate", delta: 5, count: 3 });
    expect(s.cursor).toBe(2); // clamped at bottom
    s = reviewNavReducer(s, { type: "navigate", delta: -1, count: 3 });
    expect(s.cursor).toBe(1);
  });

  it("empty list yields cursor -1", () => {
    const s = reviewNavReducer(initialReviewNav, { type: "reset", count: 0 });
    expect(s.cursor).toBe(-1);
  });

  it("reset clears the selection but keeps a valid cursor", () => {
    const dirty = { cursor: 1, selected: ["a", "b"] };
    const s = reviewNavReducer(dirty, { type: "reset", count: 5 });
    expect(s.selected).toEqual([]);
    expect(s.cursor).toBe(1);
  });

  it("toggle adds then removes an id", () => {
    let s = reviewNavReducer(initialReviewNav, { type: "toggle", id: "x1" });
    expect(s.selected).toEqual(["x1"]);
    s = reviewNavReducer(s, { type: "toggle", id: "x2" });
    expect(s.selected).toEqual(["x1", "x2"]);
    s = reviewNavReducer(s, { type: "toggle", id: "x1" });
    expect(s.selected).toEqual(["x2"]);
  });

  it("clear-selection empties the set", () => {
    const s = reviewNavReducer({ cursor: 0, selected: ["a"] }, { type: "clear-selection" });
    expect(s.selected).toEqual([]);
  });
});

describe("keyToIntent", () => {
  it("maps navigation keys", () => {
    expect(keyToIntent("j", null)).toEqual({ kind: "navigate", delta: 1 });
    expect(keyToIntent("k", null)).toEqual({ kind: "navigate", delta: -1 });
  });

  it("a/Enter accepts any non-page_diff kind; s rejects; d defers", () => {
    expect(keyToIntent("a", "entity_provisional")).toEqual({
      kind: "decide",
      action: "accept",
    });
    expect(keyToIntent("Enter", "entity_provisional")).toEqual({
      kind: "decide",
      action: "accept",
    });
    expect(keyToIntent("s", "entity_provisional")).toEqual({
      kind: "decide",
      action: "reject",
    });
    expect(keyToIntent("d", "entity_provisional")).toEqual({
      kind: "decide",
      action: "defer",
    });
  });

  it("m accepts for BOTH merge kinds (OI-130), else no-op", () => {
    expect(keyToIntent("m", "entity_merge")).toEqual({
      kind: "decide",
      action: "accept",
    });
    expect(keyToIntent("m", "attribute_merge")).toEqual({
      kind: "decide",
      action: "accept",
    });
    expect(keyToIntent("m", "supersession")).toEqual({ kind: "none" });
    expect(keyToIntent("m", null)).toEqual({ kind: "none" });
  });

  it("attribute_merge keeps the generic decide keys (it is not a page_diff-style mode)", () => {
    expect(keyToIntent("a", "attribute_merge")).toEqual({ kind: "decide", action: "accept" });
    expect(keyToIntent("s", "attribute_merge")).toEqual({ kind: "decide", action: "reject" });
    expect(keyToIntent("d", "attribute_merge")).toEqual({ kind: "decide", action: "defer" });
  });

  it("space and x toggle selection; unknown keys are no-ops", () => {
    expect(keyToIntent(" ", "entity_merge")).toEqual({ kind: "toggle-select" });
    expect(keyToIntent("x", "entity_merge")).toEqual({ kind: "toggle-select" });
    expect(keyToIntent("z", "entity_merge")).toEqual({ kind: "none" });
  });

  it("x/space cannot select a batch-barred kind — no keyboard bypass of the disabled checkbox", () => {
    expect(keyToIntent("x", "attribute_merge")).toEqual({ kind: "none" });
    expect(keyToIntent(" ", "attribute_merge")).toEqual({ kind: "none" });
    // page_diff already had its own mode; pinned here so both barred kinds agree.
    expect(keyToIntent("x", "page_diff")).toEqual({ kind: "none" });
  });

  it("page_diff: a/Enter publishes, s keeps prior (M4/D-IMPL-56)", () => {
    expect(keyToIntent("a", "page_diff")).toEqual({ kind: "page-diff", action: "publish" });
    expect(keyToIntent("Enter", "page_diff")).toEqual({ kind: "page-diff", action: "publish" });
    expect(keyToIntent("s", "page_diff")).toEqual({ kind: "page-diff", action: "keep" });
  });

  it("page_diff: navigation still works, but merge/defer/toggle-select are no-ops", () => {
    expect(keyToIntent("j", "page_diff")).toEqual({ kind: "navigate", delta: 1 });
    expect(keyToIntent("k", "page_diff")).toEqual({ kind: "navigate", delta: -1 });
    expect(keyToIntent("m", "page_diff")).toEqual({ kind: "none" });
    expect(keyToIntent("d", "page_diff")).toEqual({ kind: "none" });
    expect(keyToIntent("x", "page_diff")).toEqual({ kind: "none" });
    expect(keyToIntent(" ", "page_diff")).toEqual({ kind: "none" });
  });
});
