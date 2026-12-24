// Sources rail (session 138 lane L-A; rebuilt from the Wave 6a Task A7 CitationRail tests). Every entry
// resolves its own span (or page image for visual chunks) via GET /chunks/{id}/view — the provenance viewer
// (invariant 1/2: renders a persisted span, never a hand-edited one). Test names say which old test each
// one replaces where the behaviour moved.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChunkView, CitationClaimRow, CitationPoint, CitationSynth } from "../api/types";
import {
  WIRE_CHUNK_CITE,
  WIRE_CITATIONS,
  WIRE_CLAIM_ROW_CITE,
  WIRE_PAGE_CITE,
} from "./citationFixtures";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, chunkView: vi.fn(), api: vi.fn() };
});
vi.mock("../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/endpoints")>();
  return { ...actual, getPageSources: vi.fn() };
});
import { api, chunkView } from "../api/client";
import { getPageSources } from "../api/endpoints";

import { LanguageDirections, directionMap } from "./bidi";
import { CitationRail, citeTitle, resolveCite } from "./CitationRail";

const chunkViewMock = vi.mocked(chunkView);
const apiMock = vi.mocked(api);
const pageSourcesMock = vi.mocked(getPageSources);

function view(over: Partial<ChunkView> = {}): ChunkView {
  return {
    text: "before HIGHLIGHT after",
    char_start: 7,
    char_end: 16,
    doc_id: "doc-1",
    doc_title: "Doc 1",
    page: 3,
    language: "en",
    visual: false,
    page_image_url: null,
    ...over,
  };
}

beforeEach(() => {
  chunkViewMock.mockResolvedValue(view());
  apiMock.mockResolvedValue({
    page_id: "page-1",
    kind: "entity",
    entity_id: null,
    topic_slug: null,
    title: "Entity Page 1",
    current_rev: 1,
    markdown: "# Entity Page 1\n\n> notice\n\nLead paragraph about it [[c:abc]].\n\n## More",
    generator_version: null,
  });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const wrap = (ui: ReactElement) => render(<MemoryRouter>{ui}</MemoryRouter>);

function cite(n: number, overrides: Partial<CitationPoint> = {}): CitationPoint {
  return {
    cite_id: n,
    chunk_id: `chunk-${n}`,
    doc_id: `doc-${n}`,
    doc_title: `Doc ${n}`,
    page: n,
    char_start: 0,
    char_end: 5,
    visual: false,
    ...overrides,
  };
}

function pageCite(n: number, overrides: Partial<CitationSynth> = {}): CitationSynth {
  return {
    cite_id: n,
    kind: "page",
    ref_id: `page-${n}`,
    title: `Entity Page ${n}`,
    page_kind: "entity",
    source_type: null,
    language: null,
    page: null,
    visual: false,
    ...overrides,
  };
}

function chunkCiteV2(n: number, overrides: Partial<CitationSynth> = {}): CitationSynth {
  return {
    cite_id: n,
    kind: "chunk",
    ref_id: `chunk-${n}`,
    title: `Chunk Source ${n}`,
    page_kind: null,
    source_type: "spec",
    language: "en",
    page: null,
    visual: false,
    ...overrides,
  };
}

const entry = (n: number) => document.getElementById(`source-${n}`) as HTMLElement;

describe("CitationRail (sources rail)", () => {
  it("renders nothing when there are no citations", () => {
    const { container } = wrap(
      <CitationRail citations={[]} activeCiteId={null} onSelect={() => {}} />,
    );
    expect(container.firstChild).toBeNull();
  });

  // replaces "lists a chip per citation and calls onSelect when clicked"
  it("lists one entry per citation in delivered order and selects on click", () => {
    const onSelect = vi.fn();
    wrap(<CitationRail citations={[cite(1), cite(2)]} activeCiteId={null} onSelect={onSelect} />);
    const list = screen.getByRole("list", { name: "Sources" });
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((li) => li.id),
    ).toEqual(["source-1", "source-2"]);
    fireEvent.click(within(entry(2)).getByRole("button", { name: /Doc 2/ }));
    expect(onSelect).toHaveBeenCalledWith(2);
  });

  it("the entry number jumps to the cite in the answer (or selects when no jump handler)", () => {
    const onJump = vi.fn();
    const onSelect = vi.fn();
    wrap(
      <CitationRail
        citations={[cite(1)]}
        activeCiteId={null}
        onSelect={onSelect}
        onJumpToText={onJump}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Show source 1 in the answer" }));
    expect(onJump).toHaveBeenCalledWith(1);
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("reports hover on an entry so the prose can light its marks", () => {
    const onHover = vi.fn();
    wrap(
      <CitationRail
        citations={[cite(1)]}
        activeCiteId={null}
        onSelect={() => {}}
        onHover={onHover}
      />,
    );
    fireEvent.mouseEnter(entry(1));
    expect(onHover).toHaveBeenLastCalledWith(1);
    fireEvent.mouseLeave(entry(1));
    expect(onHover).toHaveBeenLastCalledWith(null);
  });

  // replaces "fetches and highlights the source span for a selected text citation" — every entry now
  // shows its excerpt, selected or not.
  it("fetches every entry's excerpt and highlights the cited span", async () => {
    wrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    // W11-DEL D-04 (DEL-6's D-6): a point cite names its document, sent with the request in the team corpus
    await waitFor(() =>
      expect(chunkViewMock).toHaveBeenCalledWith("chunk-1", undefined, { docId: "doc-1" }),
    );
    const mark = await screen.findByText("HIGHLIGHT");
    expect(mark.tagName).toBe("MARK");
    expect(within(entry(1)).getByText(/p\. 1/)).toBeTruthy();
  });

  it("trims a long excerpt around the span (context ellipses) and keeps the span", async () => {
    const pre = "a ".repeat(400);
    const span = "THE CITED SPAN";
    chunkViewMock.mockResolvedValue(
      view({
        text: `${pre}${span} ${"b ".repeat(400)}`,
        char_start: pre.length,
        char_end: pre.length + span.length,
      }),
    );
    wrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    const mark = await screen.findByText(span);
    const p = mark.parentElement as HTMLElement;
    expect(p.textContent?.startsWith("…")).toBe(true);
    expect(p.textContent?.endsWith("…")).toBe(true);
    expect((p.textContent ?? "").length).toBeLessThan(400);
  });

  it("shows the page image for a visual chunk instead of a text excerpt", async () => {
    chunkViewMock.mockResolvedValue(
      view({
        text: "",
        char_start: 0,
        char_end: 0,
        visual: true,
        page: 5,
        page_image_url: "/derived/doc-2/p5.png",
      }),
    );
    wrap(<CitationRail citations={[cite(2)]} activeCiteId={null} onSelect={() => {}} />);
    const img = await screen.findByRole("img");
    expect(img.getAttribute("src")).toBe("/derived/doc-2/p5.png");
  });

  it("surfaces a load failure without crashing", async () => {
    chunkViewMock.mockRejectedValue(new Error("not found"));
    wrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    expect(await screen.findByText(/not found/)).toBeTruthy();
  });

  // replaces "marks the active chip distinctly from inactive chips"
  it("lights the active entry distinctly and marks it pressed", () => {
    wrap(<CitationRail citations={[cite(1), cite(2)]} activeCiteId={2} onSelect={() => {}} />);
    expect(entry(2).className).not.toBe(entry(1).className);
    expect(
      within(entry(2)).getByRole("button", { name: /Doc 2/ }).getAttribute("aria-pressed"),
    ).toBe("true");
    expect(
      within(entry(1)).getByRole("button", { name: /Doc 1/ }).getAttribute("aria-pressed"),
    ).toBe("false");
  });

  it("scrolls the active entry into view on every activation", () => {
    const spy = vi.fn();
    Element.prototype.scrollIntoView = spy;
    const { rerender } = wrap(
      <CitationRail
        citations={[cite(1), cite(2)]}
        activeCiteId={2}
        activation={1}
        onSelect={() => {}}
      />,
    );
    expect(spy).toHaveBeenCalledTimes(1);
    rerender(
      <MemoryRouter>
        <CitationRail
          citations={[cite(1), cite(2)]}
          activeCiteId={2}
          activation={2}
          onSelect={() => {}}
        />
      </MemoryRouter>,
    );
    expect(spy).toHaveBeenCalledTimes(2);
    // @ts-expect-error -- remove the test stub again
    delete Element.prototype.scrollIntoView;
  });

  // replaces "renders a v2 page cite by title (never `undefined`) and does not call chunkView"
  it("renders a page cite by title with its lead paragraph and an Open page link; never calls chunkView", async () => {
    wrap(<CitationRail citations={[pageCite(1)]} activeCiteId={null} onSelect={() => {}} />);
    const e = entry(1);
    expect(e.textContent).toContain("Entity Page 1");
    expect(e.textContent).toContain("Knowledge page · entity");
    expect(e.textContent).not.toMatch(/undefined/);
    expect(await within(e).findByText("Lead paragraph about it.")).toBeTruthy();
    const link = within(e).getByRole("link", { name: /Open page/ });
    expect(link.getAttribute("href")).toBe("/pages/page-1");
    expect(chunkViewMock).not.toHaveBeenCalled();
  });

  it("page sources open in the passage modal from the page's markers (OI-776)", async () => {
    pageSourcesMock.mockResolvedValue({
      page_id: "page-1",
      marker: "c:abc",
      truncated: false,
      sources: [
        {
          claim_id: "cl1",
          cluster_id: "abc",
          primary: true,
          advisory: false,
          doc_id: "d1",
          doc_title: "Source document",
          chunk_id: "ch1",
          span_start: 1,
          span_end: 5,
          excerpt: "the quoted claim",
          language: "en",
          page: 2,
        },
      ],
    });
    wrap(<CitationRail citations={[pageCite(1)]} activeCiteId={null} onSelect={() => {}} />);
    fireEvent.click(within(entry(1)).getByRole("button", { name: "Page sources" }));
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText("the quoted claim")).toBeTruthy();
    expect(pageSourcesMock).toHaveBeenCalledWith("page-1", "c:abc");
  });

  it("resolves a v2 chunk cite through /chunks/{ref_id}/view", async () => {
    chunkViewMock.mockResolvedValue(
      view({ text: "before HIT after", char_start: 7, char_end: 10 }),
    );
    wrap(<CitationRail citations={[chunkCiteV2(3)]} activeCiteId={null} onSelect={() => {}} />);
    await waitFor(() => expect(chunkViewMock).toHaveBeenCalledWith("chunk-3"));
    expect(await screen.findByText("HIT")).toBeTruthy();
    expect(entry(3).textContent).toContain("Spec · English");
  });

  it("Open passage shows the whole passage with the span highlighted in a modal", async () => {
    wrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    await screen.findByText("HIGHLIGHT");
    fireEvent.click(within(entry(1)).getByRole("button", { name: "Open passage" }));
    const dialog = await screen.findByRole("dialog");
    const mark = within(dialog).getByText("HIGHLIGHT");
    expect(mark.tagName).toBe("MARK");
    expect(mark.parentElement?.textContent).toBe("before HIGHLIGHT after");
  });
});

// --- session 112 lane L-FE (OI-509): the claim-row citation kind -------------------------
// Fixtures are the WIRE shape: citationFixtures.ts is pinned equal (below) to the probe that
// builds the citations through the production composer + _cite_payload.
describe("CitationRail — claim rows (OI-509)", () => {
  const claimView = view({
    text: "context before. pressure: 16 bar. context after",
    char_start: 26,
    char_end: 32,
    doc_id: WIRE_CLAIM_ROW_CITE.doc_id ?? "",
    doc_title: "Datasheet [7]",
    page: null,
  });

  it("pins the fixtures to the committed wire probe (production _cite_payload output)", async () => {
    const fsModule = "node:fs";
    const fs = (await import(/* @vite-ignore */ fsModule)) as {
      readFileSync: (path: string, encoding: "utf-8") => string;
    };
    const here: string = import.meta.url;
    const probe = new URL(
      "../../../eval/reports/session-112/lanes/fe/probes/p01_claim_row_wire.lane.log",
      here,
    );
    const log = fs.readFileSync(decodeURIComponent(probe.pathname), "utf-8");
    const json = log.slice(log.indexOf("["), log.lastIndexOf("]") + 1);
    expect(JSON.parse(json)).toEqual([WIRE_PAGE_CITE, WIRE_CHUNK_CITE, WIRE_CLAIM_ROW_CITE]);
  });

  // replaces "labels a claim-row chip as a fact with its document, distinct from a chunk chip"
  it("labels a claim-row entry as a fact with its document", () => {
    wrap(<CitationRail citations={WIRE_CITATIONS} activeCiteId={null} onSelect={() => {}} />);
    const e = entry(3);
    expect(e.textContent).toContain("Pump P-1 · rated pressure = 16 bar");
    expect(e.textContent).toContain("Datasheet [7]");
    expect(e.textContent).not.toMatch(/undefined|null/);
    expect(citeTitle(WIRE_CLAIM_ROW_CITE)).toBe(
      "Pump P-1 · rated pressure = 16 bar — Datasheet [7]",
    );
  });

  it("resolves the claim's EXACT span through the chunk route with the claim offsets", async () => {
    chunkViewMock.mockResolvedValue(claimView);
    wrap(<CitationRail citations={WIRE_CITATIONS} activeCiteId={3} onSelect={() => {}} />);
    await waitFor(() =>
      expect(chunkViewMock).toHaveBeenCalledWith(
        WIRE_CLAIM_ROW_CITE.ref_id,
        { start: 100, end: 106 },
        // W11-DEL D-04 (DEL-6's D-6): a claim row names its document, sent in the team corpus
        { docId: WIRE_CLAIM_ROW_CITE.doc_id },
      ),
    );
    const mark = await within(entry(3)).findByText("16 bar", { selector: "mark" });
    expect(mark.tagName).toBe("MARK");
    const detail = within(entry(3)).getByLabelText("Claim row");
    expect(detail.textContent).toContain("Pump P-1 · rated pressure = 16 bar");
    expect(detail.textContent).toContain("4 supporting documents");
    expect(detail.textContent).toContain("advisory");
    expect(detail.textContent).toContain("claim0");
  });

  it("keeps a chunk cite's request byte-identical (no span argument)", async () => {
    wrap(<CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />);
    await waitFor(() => expect(chunkViewMock).toHaveBeenCalled());
    expect(chunkViewMock.mock.calls[0]).toEqual([WIRE_CHUNK_CITE.ref_id]);
  });

  it("an advisory=false row carries no advisory badge", async () => {
    chunkViewMock.mockResolvedValue(claimView);
    const row = { ...WIRE_CLAIM_ROW_CITE, advisory: false };
    wrap(<CitationRail citations={[row]} activeCiteId={null} onSelect={() => {}} />);
    await screen.findByText("16 bar", { selector: "mark" });
    expect(screen.getByLabelText("Claim row").textContent).not.toContain("advisory");
  });

  it("a server WITHOUT the fact fields still renders the row (claim id), never 'undefined'", () => {
    const bare: CitationClaimRow = { ...WIRE_CLAIM_ROW_CITE };
    delete bare.entity;
    delete bare.attribute;
    delete bare.value;
    wrap(<CitationRail citations={[bare]} activeCiteId={null} onSelect={() => {}} />);
    expect(entry(3).textContent).toContain("claim claim0");
    expect(entry(3).textContent).not.toMatch(/undefined|null/);
  });

  // KNOWN-WORSE 1: a claim row whose span is missing cannot resolve to its raw span. It must
  // say so — never fall back silently to a whole-chunk highlight posing as the claim.
  it("a claim row with no span is marked unrenderable and fetches nothing", () => {
    const broken = { ...WIRE_CLAIM_ROW_CITE, char_start: null, char_end: null };
    wrap(<CitationRail citations={[broken]} activeCiteId={3} onSelect={() => {}} />);
    expect(entry(3).textContent).toMatch(/unrenderable citation/i);
    expect(screen.getByRole("status", { name: "Unrenderable citation" })).toBeTruthy();
    expect(resolveCite(broken).variant).toBe("unrenderable");
    expect(chunkViewMock).not.toHaveBeenCalled();
  });

  // KNOWN-WORSE 2: an unknown kind must not crash the rail, must not vanish, and must not be
  // resolved as a chunk (its ref_id is not known to be a chunk id).
  it("an unknown citation kind renders a visible 'unrenderable citation' marker", () => {
    const onSelect = vi.fn();
    wrap(<CitationRail citations={[WIRE_CITATIONS[3]]} activeCiteId={4} onSelect={onSelect} />);
    const e = entry(4);
    expect(e.textContent).toContain("hologram");
    const detail = screen.getByRole("status", { name: "Unrenderable citation" });
    expect(detail.textContent).toContain("hologram");
    expect(chunkViewMock).not.toHaveBeenCalled();
    fireEvent.click(within(e).getByRole("button", { name: /Unrenderable citation/ }));
    expect(onSelect).toHaveBeenCalledWith(4);
  });

  it("every citation is listed — none silently dropped", () => {
    wrap(<CitationRail citations={WIRE_CITATIONS} activeCiteId={null} onSelect={() => {}} />);
    expect(screen.getAllByRole("listitem")).toHaveLength(WIRE_CITATIONS.length);
  });

  it("a claim row on a visual chunk shows the page image and states the claim offsets", async () => {
    chunkViewMock.mockResolvedValue({
      ...claimView,
      visual: true,
      page: 2,
      page_image_url: "/derived/pages/x/0002.png",
    });
    wrap(<CitationRail citations={[WIRE_CLAIM_ROW_CITE]} activeCiteId={3} onSelect={() => {}} />);
    expect((await screen.findByRole("img")).getAttribute("src")).toBe("/derived/pages/x/0002.png");
    expect(screen.getByLabelText("Claim row").textContent).toContain("characters 100–106");
  });
});

// --- Fable r1 MAJOR 1 (session 112 L-FE): offsets are Python CODE-POINT offsets -------------
describe("CitationRail — excerpt offsets are code points (astral text)", () => {
  function viewOf(text: string, start: number, end: number) {
    return view({ text, char_start: start, char_end: end, page: null });
  }

  it("an astral character BEFORE the span does not shift the claim highlight", async () => {
    // Python: 'context \U0001F600 before. pressure: 16 bar.'[28:34] == '16 bar'
    const text = "context \u{1F600} before. pressure: 16 bar.";
    expect(Array.from(text).slice(28, 34).join("")).toBe("16 bar"); // the code-point frame
    chunkViewMock.mockResolvedValue(viewOf(text, 28, 34));
    wrap(<CitationRail citations={[WIRE_CLAIM_ROW_CITE]} activeCiteId={3} onSelect={() => {}} />);
    const mark = await screen.findByText("16 bar", { selector: "mark" });
    expect(mark.textContent).toBe("16 bar");
    expect(mark.parentElement?.textContent).toBe(text);
  });

  it("an astral character INSIDE the span is highlighted whole", async () => {
    // Python: 'pre \U0001D400 x post'[4:7] == '\U0001D400 x'
    const text = "pre \u{1D400} x post";
    chunkViewMock.mockResolvedValue(viewOf(text, 4, 7));
    wrap(<CitationRail citations={[cite(1)]} activeCiteId={1} onSelect={() => {}} />);
    const mark = await screen.findByText("\u{1D400} x", { selector: "mark" });
    expect(mark.textContent).toBe("\u{1D400} x");
    expect(mark.parentElement?.textContent).toBe(text);
  });
});

// --- Session 138 lane L-FIX (frontend review M4 / M1) ----------------------------------------------------------
describe("CitationRail — cited first, the rest of the context collapsed (review M4)", () => {
  const four = [cite(1), cite(2), cite(3), cite(4)];

  it("groups the cited entries first and collapses the uncited ones", async () => {
    wrap(
      <CitationRail
        citations={four}
        citedIds={new Set([2, 4])}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    const cited = screen.getByRole("list", { name: /Cited/ });
    expect(
      within(cited)
        .getAllByRole("listitem")
        .map((li) => li.id),
    ).toEqual(["source-2", "source-4"]);
    const toggle = screen.getByRole("button", { name: /Also in context/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(document.getElementById("source-1")).toBeNull();
    // lazy: only the cited entries fetched their excerpt
    await waitFor(() => expect(chunkViewMock).toHaveBeenCalledTimes(2));
    expect(chunkViewMock.mock.calls.map((c) => c[0])).toEqual(["chunk-2", "chunk-4"]);
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(document.getElementById("source-1")).toBeTruthy();
    await waitFor(() => expect(chunkViewMock).toHaveBeenCalledTimes(4));
  });

  it("an uncited entry has no 'show in the answer' jump; a cited one does", () => {
    wrap(
      <CitationRail
        citations={four}
        citedIds={new Set([2])}
        activeCiteId={2}
        onSelect={() => {}}
        onJumpToText={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Also in context/ }));
    expect(screen.getAllByRole("button", { name: /Show source \d+ in the answer/ })).toHaveLength(
      1,
    );
    expect(screen.getByRole("button", { name: "Show source 2 in the answer" })).toBeTruthy();
    expect(screen.getAllByText(/Not cited in the answer/)).toHaveLength(3);
  });

  it("opens the collapsed group when its entry is selected", () => {
    const { rerender } = wrap(
      <CitationRail
        citations={four}
        citedIds={new Set([2])}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    expect(document.getElementById("source-3")).toBeNull();
    rerender(
      <MemoryRouter>
        <CitationRail
          citations={four}
          citedIds={new Set([2])}
          activeCiteId={3}
          onSelect={() => {}}
        />
      </MemoryRouter>,
    );
    expect(document.getElementById("source-3")).toBeTruthy();
  });

  it("no cited entry at all -> one flat list (no empty 'Cited' group)", () => {
    wrap(
      <CitationRail
        citations={four}
        citedIds={new Set()}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    expect(screen.queryByRole("button", { name: /Also in context/ })).toBeNull();
    expect(screen.getAllByRole("listitem")).toHaveLength(4);
  });
});

describe("CitationRail — one tab stop per entry (review M1)", () => {
  it("only the title is tabbable until the entry is selected; then its actions join", async () => {
    wrap(<CitationRail citations={[cite(1), cite(2)]} activeCiteId={2} onSelect={() => {}} />);
    await screen.findAllByText("HIGHLIGHT", { selector: "mark" });
    const e1 = document.getElementById("source-1") as HTMLElement;
    const e2 = document.getElementById("source-2") as HTMLElement;
    const tabbable = (root: HTMLElement) =>
      Array.from(root.querySelectorAll<HTMLElement>("button, a")).filter((el) => el.tabIndex >= 0);
    expect(tabbable(e1).map((el) => el.hasAttribute("data-rail-entry"))).toEqual([true]);
    expect(tabbable(e2).length).toBeGreaterThan(1); // selected: number + title + Open passage
  });

  it("ArrowDown / ArrowUp / End / Home move between the entries' titles", () => {
    wrap(
      <CitationRail
        citations={[cite(1), cite(2), cite(3)]}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    const titles = Array.from(document.querySelectorAll<HTMLElement>("[data-rail-entry]"));
    titles[0].focus();
    fireEvent.keyDown(titles[0], { key: "ArrowDown" });
    expect(document.activeElement).toBe(titles[1]);
    fireEvent.keyDown(titles[1], { key: "End" });
    expect(document.activeElement).toBe(titles[2]);
    fireEvent.keyDown(titles[2], { key: "ArrowDown" });
    expect(document.activeElement).toBe(titles[2]);
    fireEvent.keyDown(titles[2], { key: "Home" });
    expect(document.activeElement).toBe(titles[0]);
    fireEvent.keyDown(titles[0], { key: "ArrowUp" });
    expect(document.activeElement).toBe(titles[0]);
  });
});

describe("CitationRail right-to-left (Farsi DESIGN §2.10 items 1, 7)", () => {
  const dirs = directionMap([
    { code: "fa", direction: "rtl" },
    { code: "en", direction: "ltr" },
  ]);
  const rtlWrap = (ui: ReactElement) =>
    wrap(<LanguageDirections.Provider value={dirs}>{ui}</LanguageDirections.Provider>);

  it("puts dir (from the registry direction) beside lang on the excerpt", async () => {
    chunkViewMock.mockResolvedValue(
      view({ text: "پیش متن بعد", char_start: 4, char_end: 7, language: "fa" }),
    );
    rtlWrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    const mark = await screen.findByText("متن");
    const p = mark.parentElement as HTMLElement;
    expect(p.getAttribute("lang")).toBe("fa");
    expect(p.getAttribute("dir")).toBe("rtl");
  });

  it("an English excerpt stays dir=ltr", async () => {
    rtlWrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    const mark = await screen.findByText("HIGHLIGHT");
    expect((mark.parentElement as HTMLElement).getAttribute("dir")).toBe("ltr");
  });

  it("snaps a highlight edge that splits an Arabic-script word to the word boundary", async () => {
    chunkViewMock.mockResolvedValue(
      view({ text: "سلام دنیا خوب", char_start: 2, char_end: 7, language: "fa" }),
    );
    rtlWrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    const mark = await screen.findByText("سلام دنیا");
    expect(mark.tagName).toBe("MARK");
  });

  it("truncation ellipses sit on the logical start/end of an rtl excerpt", async () => {
    const pre = "الف ".repeat(200);
    const span = "متن نقل شده";
    chunkViewMock.mockResolvedValue(
      view({
        text: `${pre}${span} ${"ب ".repeat(200)}`,
        char_start: pre.length,
        char_end: pre.length + span.length,
        language: "fa",
      }),
    );
    rtlWrap(<CitationRail citations={[cite(1)]} activeCiteId={null} onSelect={() => {}} />);
    const mark = await screen.findByText(span);
    const p = mark.parentElement as HTMLElement;
    expect(p.getAttribute("dir")).toBe("rtl");
    expect(p.firstChild?.textContent).toBe("…");
    expect(p.lastChild?.textContent).toBe("…");
  });

  it("the entry title (document / entity name) is dir=auto", async () => {
    rtlWrap(
      <CitationRail
        citations={[cite(1, { doc_title: "گزارش سالانه" })]}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    const title = await screen.findByText("گزارش سالانه");
    expect(title.getAttribute("dir")).toBe("auto");
  });
});

// Lane s147-inlinepics (lane s147-small review L-1 .. L-3; owner R-147-23).
describe("CitationRail — cited pictures (review L-1 .. L-3)", () => {
  const SHA = "b".repeat(64);
  const CROP = `/derived/pages/${SHA}/0005-f01.png`;
  const RENDER = `/derived/pages/${SHA}/0005.png`;

  it("a visual entry showing the figure's own crop says 'Open picture' and offers the full page beside it", async () => {
    chunkViewMock.mockResolvedValue(
      view({
        text: "",
        char_start: 0,
        char_end: 0,
        visual: true,
        page: 5,
        page_image_url: CROP,
        page_image_kind: "figure",
        picture_url: CROP,
        page_render_url: RENDER,
        picture_label: null,
      }),
    );
    wrap(<CitationRail citations={[cite(2)]} activeCiteId={2} onSelect={() => {}} />);
    const img = await screen.findByRole("img");
    expect(img.getAttribute("alt")).toBe("Picture from Doc 1, page 5");
    expect(screen.getByRole("link", { name: /Open picture/ }).getAttribute("href")).toBe(CROP);
    expect(screen.getByRole("link", { name: /Open full page/ }).getAttribute("href")).toBe(RENDER);
    expect(screen.queryByRole("link", { name: /Open page image/ })).toBeNull();
  });

  it("a visual entry showing the full-page render keeps 'Open page image' and no second link", async () => {
    chunkViewMock.mockResolvedValue(
      view({ visual: true, page: 5, page_image_url: RENDER, page_image_kind: "page" }),
    );
    wrap(<CitationRail citations={[cite(2)]} activeCiteId={2} onSelect={() => {}} />);
    await screen.findByRole("img");
    expect(screen.getByRole("link", { name: /Open page image/ }).getAttribute("href")).toBe(RENDER);
    expect(screen.queryByRole("link", { name: /Open full page/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /Open picture/ })).toBeNull();
  });

  it("an older server (no page_image_kind) reads exactly as before", async () => {
    chunkViewMock.mockResolvedValue(view({ visual: true, page: 5, page_image_url: RENDER }));
    wrap(<CitationRail citations={[cite(2)]} activeCiteId={2} onSelect={() => {}} />);
    const img = await screen.findByRole("img");
    expect(img.getAttribute("alt")).toBe("Doc 1, page 5");
    expect(screen.getByRole("link", { name: /Open page image/ })).toBeTruthy();
  });

  it("a cited picture DESCRIPTION keeps its highlighted text and shows the picture it describes", async () => {
    chunkViewMock.mockResolvedValue(
      view({ picture_url: CROP, page_render_url: RENDER, picture_label: "Figure 2. Flow chart" }),
    );
    wrap(<CitationRail citations={[cite(3)]} activeCiteId={3} onSelect={() => {}} />);
    expect((await screen.findByText("HIGHLIGHT")).tagName).toBe("MARK");
    const img = await screen.findByRole("img");
    expect(img.getAttribute("src")).toBe(CROP);
    expect(img.getAttribute("alt")).toBe("Figure 2. Flow chart");
    expect(screen.getByRole("link", { name: /Open picture/ }).getAttribute("href")).toBe(CROP);
    expect(screen.getByRole("link", { name: /Open full page/ }).getAttribute("href")).toBe(RENDER);
  });

  it("a plain text passage shows no picture and no picture links", async () => {
    wrap(<CitationRail citations={[cite(1)]} activeCiteId={1} onSelect={() => {}} />);
    await screen.findByText("HIGHLIGHT");
    expect(screen.queryByRole("img")).toBeNull();
    expect(screen.queryByRole("link", { name: /Open (picture|full page|page image)/ })).toBeNull();
  });
});
