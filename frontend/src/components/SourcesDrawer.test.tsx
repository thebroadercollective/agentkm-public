// Session 141b lane L-UI, review r1 F2 (Farsi DESIGN §2.10 item 1): the drawer's excerpt is corpus text and
// carries lang + dir from the source's language.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PageSource } from "../api/types";

vi.mock("../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/endpoints")>();
  return { ...actual, getPageSources: vi.fn(), getAnswerSources: vi.fn() };
});
import { getPageSources } from "../api/endpoints";

import { LanguageDirections, directionMap } from "./bidi";
import { SourcesDrawer } from "./SourcesDrawer";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const dirs = directionMap([
  { code: "fa", direction: "rtl" },
  { code: "en", direction: "ltr" },
]);

function source(over: Partial<PageSource>): PageSource {
  return {
    claim_id: "c1",
    cluster_id: null,
    primary: false,
    advisory: false,
    doc_id: "d1",
    doc_title: "doc",
    chunk_id: "k1",
    span_start: 0,
    span_end: 4,
    excerpt: "synthetic excerpt",
    language: "en",
    page: null,
    ...over,
  } as PageSource;
}

describe("SourcesDrawer excerpt direction", () => {
  it.each([
    ["fa", "rtl"],
    ["en", "ltr"],
    [null, "auto"],
  ] as const)("language %s -> excerpt dir %s", async (language, dir) => {
    vi.mocked(getPageSources).mockResolvedValue({
      page_id: "p1",
      marker: "c:1",
      sources: [source({ language, excerpt: `excerpt-${dir}` })],
      truncated: false,
    });
    render(
      <LanguageDirections.Provider value={dirs}>
        <SourcesDrawer pageId="p1" marker="c:1" onClose={() => {}} />
      </LanguageDirections.Provider>,
    );
    const q = await screen.findByText(`excerpt-${dir}`);
    expect(q.tagName).toBe("BLOCKQUOTE");
    expect(q.getAttribute("dir")).toBe(dir);
    expect(q.getAttribute("lang")).toBe(language ?? null);
  });
});
