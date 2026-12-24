import { describe, expect, it } from "vitest";

import { PACKS } from "../api/mock/data";
import { countsTable } from "./Packs";

describe("countsTable", () => {
  it("keeps every item for each pack shape (extract, generate, adjudication)", () => {
    for (const p of PACKS) {
      const { cols, rows, cell } = countsTable(p);
      const sum = rows.reduce((a, r) => a + cols.reduce((b, c) => b + (cell[`${r.key}|${c}`] ?? 0), 0), 0);
      expect(sum).toBe(Object.values(p.counts).reduce((a, b) => a + b, 0));
    }
  });
  it("uses families as columns for generate, topics for extract, one column for adjudication", () => {
    const by = (s: string) => countsTable(PACKS.find((p) => p.suite === s)!);
    expect(by("generate").cols).toEqual(["cross", "point", "synthesis", "unanswerable"]);
    expect(by("extract").cols).toEqual(["hydro", "seismo", "software", "synthetic"]);
    expect(by("adjudication").cols).toEqual(["All"]);
    expect(by("adjudication").rows.map((r) => r.lang)).toEqual(["en", "ru", "zh"]);
  });
});
