// Session 141b lane L-UI (Farsi DESIGN §2.10 item 1): the passage and quote blocks carry dir beside lang.
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ChunkView } from "../api/types";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, chunkView: vi.fn(), api: vi.fn() };
});
vi.mock("../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/endpoints")>();
  return { ...actual, getPageSources: vi.fn() };
});
import { api } from "../api/client";
import { getPageSources } from "../api/endpoints";

import { LanguageDirections, directionMap } from "./bidi";
import { SourcePassageModal } from "./SourcePassageModal";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const dirs = directionMap([
  { code: "fa", direction: "rtl" },
  { code: "en", direction: "ltr" },
]);
const wrap = (ui: ReactElement) =>
  render(
    <MemoryRouter>
      <LanguageDirections.Provider value={dirs}>{ui}</LanguageDirections.Provider>
    </MemoryRouter>,
  );

function view(over: Partial<ChunkView> = {}): ChunkView {
  return {
    text: "پیش متن بعد",
    char_start: 4,
    char_end: 7,
    doc_id: "doc-1",
    doc_title: "Doc 1",
    page: null,
    language: "fa",
    visual: false,
    page_image_url: null,
    ...over,
  };
}

describe("SourcePassageModal direction", () => {
  it("the chunk passage carries dir=rtl beside lang=fa", async () => {
    wrap(
      <SourcePassageModal
        target={{ kind: "chunk", citeId: 1, chunkId: "c1", title: "T", view: view() }}
        onClose={() => {}}
      />,
    );
    const mark = await screen.findByText("متن");
    const p = mark.parentElement as HTMLElement;
    expect(p.getAttribute("lang")).toBe("fa");
    expect(p.getAttribute("dir")).toBe("rtl");
  });

  it("an English passage stays dir=ltr", async () => {
    wrap(
      <SourcePassageModal
        target={{
          kind: "chunk",
          citeId: 1,
          chunkId: "c1",
          title: "T",
          view: view({ text: "before SPAN after", char_start: 7, char_end: 11, language: "en" }),
        }}
        onClose={() => {}}
      />,
    );
    const mark = await screen.findByText("SPAN");
    expect((mark.parentElement as HTMLElement).getAttribute("dir")).toBe("ltr");
  });

  it("a page's quotes carry dir from their language; the lead paragraph is dir=auto", async () => {
    vi.mocked(api).mockResolvedValue({
      page_id: "p1",
      kind: "entity",
      entity_id: null,
      topic_slug: null,
      title: "P",
      current_rev: 1,
      markdown: "# P\n\nپاراگراف نخست [[c:abc]].",
      generator_version: null,
    });
    vi.mocked(getPageSources).mockResolvedValue({
      sources: [
        {
          claim_id: "k1",
          cluster_id: "abc",
          primary: true,
          advisory: false,
          doc_id: "d1",
          doc_title: "Doc",
          chunk_id: "c1",
          span_start: 0,
          span_end: 3,
          excerpt: "نقل قول",
          language: "fa",
          page: null,
        },
      ],
      truncated: false,
    } as unknown as Awaited<ReturnType<typeof getPageSources>>);
    wrap(
      <SourcePassageModal
        target={{ kind: "page", citeId: 1, pageId: "p1", title: "P", pageKind: "entity" }}
        onClose={() => {}}
      />,
    );
    const quote = await screen.findByText("نقل قول");
    expect(quote.getAttribute("dir")).toBe("rtl");
    expect(screen.getByText("پاراگراف نخست.").getAttribute("dir")).toBe("auto");
  });

  it("lists every relation the page's lead cites, though none has a claim id (OI-1391)", async () => {
    vi.mocked(api).mockResolvedValue({
      page_id: "p-1",
      title: "Pump",
      markdown: "It uses the seal [[rel:a-1]] and the frame [[rel:a-2]].",
    } as never);
    vi.mocked(getPageSources).mockImplementation((_page, marker) =>
      Promise.resolve({
        page_id: "p-1",
        marker,
        truncated: false,
        sources: [
          {
            claim_id: null,
            relation_id: marker.slice(4),
            cluster_id: null,
            primary: false,
            advisory: false,
            doc_id: "d",
            doc_title: "Doc",
            chunk_id: "k",
            span_start: 0,
            span_end: 3,
            excerpt: `quote of ${marker}`,
            language: "en",
            page: null,
          },
        ],
      }),
    );
    wrap(
      <SourcePassageModal
        target={{ kind: "page", citeId: 1, pageId: "p-1", title: "Pump", pageKind: "entity" }}
        onClose={() => {}}
      />,
    );
    expect(await screen.findByText(/quote of rel:a-1/)).toBeTruthy();
    expect(screen.getByText(/quote of rel:a-2/)).toBeTruthy();
  });
});
