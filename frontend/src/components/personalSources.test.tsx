// PUS-P5-X2 and PUS-T5.1 (session 142 lane E-UI).
//  * A citation to a passage no longer in the owner's store reads "Source deleted or updated", never a dead link or a
//    "could not be loaded" error (the rail, both passage modals and a conversation's source card).
//  * No `src` or `href` points at a scoped API route: an image element or a plain link sends no scope header, so in
//    scope `mine` a page image comes only from /me/store/pages/ (CONTRACTS C-C 3.1). The DOM scan is shown to catch
//    a planted element.
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import { type RequestScope, isHeaderlessScopedFetch, setRequestScope } from "../api/scope";
import type { ChunkView } from "../api/types";
import { WIRE_CHUNK_CITE } from "./citationFixtures";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, chunkView: vi.fn(), api: vi.fn() };
});
import { api, chunkView } from "../api/client";

import { CitationRail } from "./CitationRail";
import { PassageModal } from "./PassageModal";
import { StaticScopeProvider } from "./scope/ScopeContext";
import { SourcePassageModal } from "./SourcePassageModal";
import { SourceStatus } from "../views/ask/SourceStatus";
import type { ConvSource } from "../views/askReducer";

const chunkViewMock = vi.mocked(chunkView);
const SHA = "a".repeat(64);

function view(over: Partial<ChunkView> = {}): ChunkView {
  return {
    text: "before HIGHLIGHT after",
    char_start: 7,
    char_end: 16,
    doc_id: "doc-1",
    doc_title: "Synthetic doc",
    page: 3,
    language: "en",
    visual: false,
    page_image_url: null,
    ...over,
  };
}

function inScope(scope: RequestScope, ui: ReactElement) {
  return render(
    <StaticScopeProvider scope={scope}>
      <MemoryRouter>{ui}</MemoryRouter>
    </StaticScopeProvider>,
  );
}

/** Every element attribute the browser would fetch WITHOUT the scope header from a scoped API route. */
function headerlessScopedFetches(root: ParentNode = document.body): string[] {
  const out: string[] = [];
  root.querySelectorAll("[src]").forEach((el) => {
    const v = el.getAttribute("src") ?? "";
    if (isHeaderlessScopedFetch("src", v)) out.push(`${el.tagName.toLowerCase()} src=${v}`);
  });
  root.querySelectorAll("[href]").forEach((el) => {
    const v = el.getAttribute("href") ?? "";
    if (isHeaderlessScopedFetch("href", v)) out.push(`${el.tagName.toLowerCase()} href=${v}`);
  });
  return out;
}

beforeEach(() => {
  vi.mocked(api).mockResolvedValue({});
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  setRequestScope("corpus");
});

const deleted404 = () => new ApiError(404, "chunk c-1 not found");

describe("a cited source no longer in the store (PUS-P5-X2)", () => {
  it("the sources rail says Source deleted or updated and offers no dead Open passage", async () => {
    chunkViewMock.mockRejectedValue(deleted404());
    inScope(
      "mine",
      <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(
      /^Source deleted or updated\./,
    );
    expect(screen.queryByText(/could not be loaded/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Open passage" })).toBeNull();
  });

  it("control: in the team corpus a 404 reads in the shared store's words, not scope mine's (W11-DEL DEL-7, D-04)", async () => {
    // Was "a 404 keeps today's error text": the rulings R-147-72 / R-147-73 (D-04) keep past answers in the shared
    // store and show a gone source as removed or updated (DESIGN-W11DEL r1 A45.7); sharedSourceGone.test.tsx.
    chunkViewMock.mockRejectedValue(deleted404());
    inScope(
      "corpus",
      <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(
      /^Source removed or updated\./,
    );
    expect(screen.queryByText(/Source deleted or updated/)).toBeNull();
    expect(screen.queryByText(/could not be loaded/)).toBeNull();
  });

  it("the text never asserts a deletion: a re-indexed document keeps its doc_id and stays in the store (review MAJOR-1)", async () => {
    chunkViewMock.mockRejectedValue(deleted404());
    inScope(
      "mine",
      <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    const text = (await screen.findByTestId("source-gone")).textContent ?? "";
    expect(text).toMatch(/deleted, or replaced by a newer version/);
    expect(text).not.toMatch(/was deleted from your store/);
  });

  it("another failure in scope mine is still an error, not a deletion", async () => {
    chunkViewMock.mockRejectedValue(new ApiError(500, "boom"));
    inScope(
      "mine",
      <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    expect(await screen.findByText(/could not be loaded: boom/)).toBeTruthy();
  });

  it("the passage modal (from a page's sources) says Source deleted or updated", async () => {
    chunkViewMock.mockRejectedValue(deleted404());
    inScope(
      "mine",
      <SourcePassageModal
        target={{ kind: "chunk", citeId: 1, chunkId: "c-1", title: "Synthetic doc" }}
        onClose={() => {}}
      />,
    );
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(
      /Source deleted or updated/,
    );
  });

  it("the inspector's passage modal says Source deleted or updated", async () => {
    chunkViewMock.mockRejectedValue(deleted404());
    inScope(
      "mine",
      <PassageModal target={{ chunkId: "c-1", title: "Synthetic doc" }} onClose={() => {}} />,
    );
    expect(
      await screen.findByText(
        /Source deleted or updated\. This passage is no longer in your store/,
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/Could not load the passage/)).toBeNull();
  });

  it("a conversation's source card says Source deleted or updated in scope mine, removed or updated in the corpus", () => {
    // W11-DEL DEL-7 (D-04): the corpus words were "no longer available"; they now name the shared store's two outcomes.
    const src = {
      citeN: 4,
      citation: WIRE_CHUNK_CITE,
      available: false,
    } as unknown as ConvSource;
    inScope("mine", <SourceStatus source={src} />);
    expect(screen.getByTestId("source-gone").textContent).toMatch(/Source deleted or updated/);
    cleanup();
    inScope("corpus", <SourceStatus source={src} />);
    expect(screen.getByTestId("source-gone").textContent).toMatch(/Source removed or updated/);
    expect(screen.queryByText(/Source deleted or updated/)).toBeNull();
  });
});

describe("no src or href points at a scoped API route (PUS-T5.1, C-C 3.1)", () => {
  it("the scan catches a planted image element and a planted download link", () => {
    render(
      <div>
        <img src="/chunks/c-1/view" alt="" />
        <a href="/conversations/c-1/export.md">export</a>
        <a href="/ask/c/c-1">a navigation</a>
        <img src={`/me/store/pages/${SHA}/1.png`} alt="" />
      </div>,
    );
    expect(headerlessScopedFetches()).toEqual([
      "img src=/chunks/c-1/view",
      "a href=/conversations/c-1/export.md",
    ]);
  });

  it("a personal visual source shows its /me/store/pages/ image in the rail and the modal", async () => {
    chunkViewMock.mockResolvedValue(
      view({ visual: true, page_image_url: `/me/store/pages/${SHA}/3.png` }),
    );
    inScope(
      "mine",
      <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    const img = await screen.findByRole("img");
    expect(img.getAttribute("src")).toBe(`/me/store/pages/${SHA}/3.png`);
    fireEvent.click(screen.getByRole("button", { name: "Open passage" }));
    await waitFor(() => expect(document.querySelectorAll("img").length).toBeGreaterThan(1));
    expect(headerlessScopedFetches()).toEqual([]);
  });

  it("in scope mine an image URL outside /me/store/pages/ is never rendered (no src, no href)", async () => {
    chunkViewMock.mockResolvedValue(
      view({ visual: true, page_image_url: `/derived/pages/${SHA}/3.png` }),
    );
    inScope(
      "mine",
      <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    await screen.findByText(/HIGHLIGHT/);
    expect(document.querySelector(`[src*="/derived/pages/"]`)).toBeNull();
    expect(document.querySelector(`[href*="/derived/pages/"]`)).toBeNull();
  });

  it("control: in the team corpus the corpus page image renders as before", async () => {
    chunkViewMock.mockResolvedValue(
      view({ visual: true, page_image_url: `/derived/pages/${SHA}/3.png` }),
    );
    inScope(
      "corpus",
      <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    expect((await screen.findByRole("img")).getAttribute("src")).toBe(
      `/derived/pages/${SHA}/3.png`,
    );
  });
});

// Lane s147-inlinepics (owner R-147-23; s147-small review L-1 .. L-3): the new picture places follow the same rule.
describe("cited pictures never fetch a corpus image in scope mine (C-C 3.1)", () => {
  it("a picture description in the rail and both modals shows only its /me/store/pages/ crop and render", async () => {
    chunkViewMock.mockResolvedValue(
      view({
        picture_url: `/me/store/pages/${SHA}/0003-f01.png`,
        page_render_url: `/me/store/pages/${SHA}/0003.png`,
      }),
    );
    inScope(
      "mine",
      <CitationRail
        citations={[WIRE_CHUNK_CITE]}
        activeCiteId={WIRE_CHUNK_CITE.cite_id}
        onSelect={() => {}}
      />,
    );
    const img = await screen.findByRole("img");
    expect(img.getAttribute("src")).toBe(`/me/store/pages/${SHA}/0003-f01.png`);
    fireEvent.click(screen.getByRole("button", { name: "Open passage" }));
    await waitFor(() => expect(document.querySelectorAll("img").length).toBeGreaterThan(1));
    expect(headerlessScopedFetches()).toEqual([]);
    cleanup();
    inScope(
      "mine",
      <PassageModal target={{ chunkId: "c-1", title: "Synthetic doc" }} onClose={() => {}} />,
    );
    await waitFor(() => expect(document.querySelectorAll("img").length).toBe(1));
    expect(headerlessScopedFetches()).toEqual([]);
  });

  it("a corpus-shaped picture URL in scope mine is dropped from the rail and the modals", async () => {
    chunkViewMock.mockResolvedValue(
      view({
        picture_url: `/derived/pages/${SHA}/0003-f01.png`,
        page_render_url: `/derived/pages/${SHA}/0003.png`,
      }),
    );
    inScope(
      "mine",
      <CitationRail
        citations={[WIRE_CHUNK_CITE]}
        activeCiteId={WIRE_CHUNK_CITE.cite_id}
        onSelect={() => {}}
      />,
    );
    await screen.findByText("HIGHLIGHT");
    expect(document.querySelectorAll("img").length).toBe(0);
    expect(screen.queryByRole("link", { name: /Open (picture|full page)/ })).toBeNull();
    cleanup();
    inScope(
      "mine",
      <SourcePassageModal
        target={{ kind: "chunk", citeId: 1, chunkId: "c-1", title: "Synthetic doc" }}
        onClose={() => {}}
      />,
    );
    await screen.findByText("HIGHLIGHT");
    expect(document.querySelectorAll("img").length).toBe(0);
    expect(document.querySelectorAll("a[href*='/derived/']").length).toBe(0);
  });
});

describe("the passage modals and cited pictures (s147-small review L-1 .. L-3)", () => {
  const CROP = `/derived/pages/${SHA}/0003-f01.png`;
  const RENDER = `/derived/pages/${SHA}/0003.png`;

  it("a visual crop is named a picture, never 'Source page', and the full page is offered beside it", async () => {
    chunkViewMock.mockResolvedValue(
      view({
        visual: true,
        page_image_url: CROP,
        page_image_kind: "figure",
        picture_url: CROP,
        page_render_url: RENDER,
      }),
    );
    inScope(
      "corpus",
      <PassageModal target={{ chunkId: "c-1", title: "Synthetic doc" }} onClose={() => {}} />,
    );
    const img = await screen.findByRole("img");
    expect(img.getAttribute("alt")).toBe("Picture from Synthetic doc, page 3");
    expect(screen.getByRole("link", { name: "Open full page" }).getAttribute("href")).toBe(RENDER);
    cleanup();
    inScope(
      "corpus",
      <SourcePassageModal
        target={{ kind: "chunk", citeId: 1, chunkId: "c-1", title: "Synthetic doc" }}
        onClose={() => {}}
      />,
    );
    expect((await screen.findByRole("img")).getAttribute("alt")).toBe(
      "Picture from Synthetic doc, page 3",
    );
    expect(screen.getByRole("link", { name: "Open picture" }).getAttribute("href")).toBe(CROP);
    expect(screen.getByRole("link", { name: "Open full page" }).getAttribute("href")).toBe(RENDER);
  });

  it("a full-page render keeps 'Source page' and no picture links", async () => {
    chunkViewMock.mockResolvedValue(
      view({ visual: true, page_image_url: RENDER, page_image_kind: "page" }),
    );
    inScope(
      "corpus",
      <PassageModal target={{ chunkId: "c-1", title: "Synthetic doc" }} onClose={() => {}} />,
    );
    expect((await screen.findByRole("img")).getAttribute("alt")).toBe("Source page");
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("a picture description shows its text AND its picture in both modals", async () => {
    chunkViewMock.mockResolvedValue(
      view({ picture_url: CROP, picture_label: "Figure 1. Nameplate" }),
    );
    inScope(
      "corpus",
      <PassageModal target={{ chunkId: "c-1", title: "Synthetic doc" }} onClose={() => {}} />,
    );
    expect((await screen.findByRole("img")).getAttribute("src")).toBe(CROP);
    expect(screen.getByText(/HIGHLIGHT/)).toBeTruthy();
    cleanup();
    inScope(
      "corpus",
      <SourcePassageModal
        target={{ kind: "chunk", citeId: 1, chunkId: "c-1", title: "Synthetic doc" }}
        onClose={() => {}}
      />,
    );
    const img = await screen.findByRole("img");
    expect(img.getAttribute("alt")).toBe("Figure 1. Nameplate");
    expect(img.getAttribute("src")).toBe(CROP);
    expect(screen.getByText("HIGHLIGHT").tagName).toBe("MARK");
    expect(screen.queryByRole("link", { name: "Open full page" })).toBeNull();
  });
});
