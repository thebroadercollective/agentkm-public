import { describe, expect, it } from "vitest";

import { fixtureTrace } from "../TraceTables.fixture";
import { fixtureAnswer, fixtureFloorMissTrace, fixtureSynthTrace } from "./inspector.fixture";
import {
  buildTraceModel,
  contextTrim,
  coverageBuckets,
  deliveredFromCitations,
  fmtMs,
  fmtScore,
  plural,
  tier3Summary,
} from "./traceModel";

describe("buildTraceModel", () => {
  it("classifies every scored passage as kept, above the floor, or below it, in rank order", () => {
    const trace = {
      ...fixtureTrace,
      stages: {
        ...fixtureTrace.stages,
        rerank: [
          { chunk_id: "chunk-c", score: 0.4 },
          { chunk_id: "chunk-b", score: 0.93 },
          { chunk_id: "chunk-v", score: 0.02 },
          { chunk_id: "chunk-a", score: 0.51 },
        ],
      },
    };
    const m = buildTraceModel(trace);
    expect(m.points.map((p) => [p.chunkId, p.rank, p.state])).toEqual([
      ["chunk-b", 1, "delivered"],
      ["chunk-a", 2, "delivered"],
      ["chunk-c", 3, "above"],
      ["chunk-v", 4, "below"],
    ]);
    expect(m.delivered).toBe(2);
    expect(m.aboveNotDelivered).toBe(1);
    expect(m.aboveFloor).toBe(3);
    expect(m.belowFloor).toBe(1);
    expect(m.bestScore).toBe(0.93);
    expect([m.tau, m.keepTop, m.kept]).toEqual([0.3, 12, 2]);
  });

  it("counts arms, the distinct candidate union and the fused list", () => {
    const m = buildTraceModel(fixtureTrace);
    expect(m.arms).toEqual([
      { name: "dense_text", count: 2, ms: 3.2 },
      { name: "dense_visual", count: 1, ms: null },
      { name: "fts", count: 2, ms: 1.9 },
    ]);
    expect(m.armUnion).toBe(4); // chunk-a, chunk-b, chunk-v, chunk-c
    expect(m.fusedCount).toBe(4);
    expect(m.rerankCount).toBe(4);
  });

  it("separates the synthesis path's page rows from the chunk rows", () => {
    const m = buildTraceModel(fixtureSynthTrace);
    expect(m.pages.map((p) => p.title)).toEqual(["Steel", "Melting point"]);
    expect(m.selectedChunks.map((c) => c.chunkId)).toEqual(["chunk-b", "chunk-a"]);
    expect(m.delivered).toBe(2);
  });

  it("reports a floor miss: nothing at or above tau, nothing kept", () => {
    const m = buildTraceModel(fixtureFloorMissTrace);
    expect(m.aboveFloor).toBe(0);
    expect(m.delivered).toBe(0);
    expect(m.belowFloor).toBe(4);
    expect(m.bestScore).toBe(0.276);
  });
});

describe("deliveredFromCitations", () => {
  it("keeps DELIVERED numbering and joins each passage's rerank score", () => {
    const m = buildTraceModel(fixtureSynthTrace);
    const items = deliveredFromCitations(fixtureAnswer.citations ?? [], m.scoreByChunk);
    expect(items.map((i) => [i.citeId, i.kind, i.title, i.score])).toEqual([
      [1, "page", "Steel", null],
      [2, "page", "Melting point", null],
      [3, "passage", "Handbook of alloys", 0.93],
      [4, "passage", "Metallurgy notes", 0.51],
    ]);
  });

  it("reads a v1 point citation by its chunk id", () => {
    const items = deliveredFromCitations(
      [
        {
          cite_id: 1,
          chunk_id: "chunk-a",
          doc_id: "d",
          doc_title: "Doc",
          page: null,
          char_start: 0,
          char_end: 5,
          visual: false,
        },
      ],
      new Map([["chunk-a", 0.7]]),
    );
    expect(items).toEqual([
      { citeId: 1, kind: "passage", title: "Doc", refId: "chunk-a", score: 0.7 },
    ]);
  });
});

describe("post_check readers", () => {
  it("sums the tier-3 batches", () => {
    expect(tier3Summary(fixtureAnswer.post_check)).toEqual({
      triggered: true,
      mode: "map_reduce",
      batches: 1,
      failedBatches: 0,
      remainderPassages: 3,
      remainderDocuments: 2,
      mappedPassages: 3,
      digests: 2,
      shippedDigests: 2,
      notesKept: 5,
      notesDropped: 1,
      wallMs: 1423.6,
    });
    expect(tier3Summary(null)).toBeNull();
    expect(tier3Summary({})).toBeNull();
  });

  it("counts the four coverage buckets, checked-not-kept included", () => {
    expect(coverageBuckets(fixtureAnswer.coverage)?.map((b) => [b.key, b.count])).toEqual([
      ["used", 2],
      ["summarised", 1],
      ["checked_not_kept", 1],
      ["not_read", 1],
    ]);
    expect(coverageBuckets(null)).toBeNull();
  });

  it("reads the context trim", () => {
    expect(contextTrim(fixtureAnswer.post_check)).toMatchObject({
      keptPages: 2,
      keptChunks: 2,
      droppedPages: 0,
      estTokens: 4800,
    });
  });
});

describe("formatters", () => {
  it("formats scores, durations and plurals", () => {
    expect(fmtScore(0.27612)).toBe("0.276");
    expect(fmtScore(null)).toBe("—");
    expect(fmtMs(3.21)).toBe("3.2 ms");
    expect(fmtMs(87.7)).toBe("88 ms");
    expect(fmtMs(2353.3)).toBe("2.35 s");
    expect(fmtMs(16747)).toBe("16.7 s");
    expect(fmtMs(undefined)).toBe("—");
    expect(plural(1, "page")).toBe("1 page");
    expect(plural(3, "page")).toBe("3 pages");
  });
});
