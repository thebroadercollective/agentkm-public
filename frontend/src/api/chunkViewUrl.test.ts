// REVIEW-DEL7-wire n-2: the chunk view's request, as client.chunkView builds it (DEL-6's D-6). Only the e2e's E-6 read
// the `?doc_id=` before this test; every component test mocks chunkView itself.
import { afterEach, describe, expect, it, vi } from "vitest";

import { chunkView } from "./client";

afterEach(() => {
  vi.unstubAllGlobals();
});

function stubFetch() {
  const fetchMock = vi.fn().mockImplementation(() =>
    Promise.resolve(
      new Response(JSON.stringify({ chunk_id: "c" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("chunkView", () => {
  it("without a document the request is the one it was (byte-identical; scope mine never passes one)", async () => {
    const f = stubFetch();
    await chunkView("c/1");
    await chunkView("c/1", { start: 2, end: 9 });
    await chunkView("c/1", undefined, {});
    expect(f.mock.calls.map((c) => c[0])).toEqual([
      "/chunks/c%2F1/view",
      "/chunks/c%2F1/view?span_start=2&span_end=9",
      "/chunks/c%2F1/view",
    ]);
  });

  it("a cited document is sent as ?doc_id=, after a span with &, encoded", async () => {
    const f = stubFetch();
    await chunkView("c1", undefined, { docId: "d 1" });
    await chunkView("c1", { start: 0, end: 4 }, { docId: "d-1" });
    expect(f.mock.calls.map((c) => c[0])).toEqual([
      "/chunks/c1/view?doc_id=d%201",
      "/chunks/c1/view?span_start=0&span_end=4&doc_id=d-1",
    ]);
  });
});
