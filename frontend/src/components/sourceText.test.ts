import { describe, expect, it } from "vitest";

import { excerptWindow, languageName, pageLead, sourceTypeLabel } from "./sourceText";

describe("excerptWindow", () => {
  it("returns the whole text when it fits", () => {
    const w = excerptWindow({ text: "ab SPAN cd", char_start: 3, char_end: 7 });
    expect(w).toEqual({
      pre: "ab ",
      mark: "SPAN",
      post: " cd",
      preCut: false,
      markCut: false,
      postCut: false,
    });
  });

  it("cuts long context at word boundaries and flags the cuts", () => {
    const pre = "word ".repeat(100);
    const post = " tail".repeat(100);
    const w = excerptWindow({
      text: `${pre}SPAN${post}`,
      char_start: pre.length,
      char_end: pre.length + 4,
    });
    expect(w.mark).toBe("SPAN");
    expect(w.preCut && w.postCut).toBe(true);
    expect(w.pre.length).toBeLessThanOrEqual(140);
    expect(w.pre.startsWith("word")).toBe(true);
  });

  it("cuts a very long span and drops the after-context", () => {
    const span = "x ".repeat(600);
    const w = excerptWindow({ text: `${span}after`, char_start: 0, char_end: span.length });
    expect(w.markCut).toBe(true);
    expect(w.post).toBe("");
    expect(w.postCut).toBe(true);
  });

  it("slices by code point (astral characters)", () => {
    const w = excerptWindow({ text: "\u{1F600}ab", char_start: 1, char_end: 3 });
    expect(w.mark).toBe("ab");
  });

  it("clamps a degenerate span", () => {
    expect(excerptWindow({ text: "abc", char_start: 5, char_end: 2 }).mark).toBe("");
  });

  it("limits=null returns everything (the passage modal)", () => {
    const text = "y ".repeat(500);
    const w = excerptWindow({ text, char_start: 10, char_end: 20 }, null);
    expect(w.pre.length + w.mark.length + w.post.length).toBe(text.length);
  });
});

describe("pageLead", () => {
  it("takes the first prose paragraph, strips markers and returns them", () => {
    const md =
      "# Title\n\n> generated notice\n\nFirst **bold** fact [[c:1]] and more [[claim:2]].\n\nSecond.";
    expect(pageLead(md)).toEqual({
      text: "First bold fact and more.",
      markers: ["c:1", "claim:2"],
    });
  });

  it("handles empty pages", () => {
    expect(pageLead(null)).toEqual({ text: "", markers: [] });
    expect(pageLead("# Only a title")).toEqual({ text: "", markers: [] });
  });
});

describe("labels", () => {
  it("names source types and languages", () => {
    expect(sourceTypeLabel("techdoc")).toBe("Technical document");
    expect(sourceTypeLabel("lab_report")).toBe("Lab report");
    expect(sourceTypeLabel(null)).toBe("Document");
    expect(languageName("ru")).toBe("Russian");
    expect(languageName("und")).toBeNull();
    expect(languageName(null)).toBeNull();
  });
});
