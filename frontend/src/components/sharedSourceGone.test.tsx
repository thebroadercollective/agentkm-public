// W11-DEL DEL-7: "source removed" in the SHARED store (PLAN-W11DEL r0 D-04; rulings R-147-72 / R-147-73; DESIGN-W11DEL
// r1 A45.7). Past answers, conversation sources and old page revisions are kept when an admin removes a document; a
// citation of a passage that left the store reads "source removed or updated" (or the state the server names), never
// a load error. The server's shapes are DEL-6's (D-6: a chunk view's 404 names `source_state` at its top level only when
// the request carries the citation's `?doc_id=`, the team corpus only; D-7: a page revision's `sources_gone` count;
// D-8: a marker read's `gone`). Synthetic values only.
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import type { CitationPoint } from "../api/types";
import { type RequestScope, setRequestScope } from "../api/scope";
import { WIRE_CHUNK_CITE, WIRE_CLAIM_ROW_CITE } from "./citationFixtures";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, chunkView: vi.fn(), api: vi.fn() };
});
import { api, chunkView } from "../api/client";

import { CitationRail } from "./CitationRail";
import { PassageModal } from "./PassageModal";
import { StaticScopeProvider } from "./scope/ScopeContext";
import { SourcePassageModal } from "./SourcePassageModal";
import { SourcesDrawer } from "./SourcesDrawer";
import {
  goneCopy,
  goneProbeDocId,
  goneState,
  namedSourceState,
  revisionSourceLabel,
} from "./sourceGone";
import { SourceStatus } from "../views/ask/SourceStatus";
import type { ConvSource } from "../views/askReducer";
import { PageView, type PageMeta, type PageRevisionMeta } from "../pages/PageView";

const chunkViewMock = vi.mocked(chunkView);

function inScope(scope: RequestScope, ui: ReactElement) {
  return render(
    <StaticScopeProvider scope={scope}>
      <MemoryRouter>{ui}</MemoryRouter>
    </StaticScopeProvider>,
  );
}

const missing404 = () =>
  new ApiError(404, "chunk c-1 not found", { detail: "chunk c-1 not found" });
const removed404 = () =>
  new ApiError(404, "chunk c-1 not found", {
    detail: "chunk c-1 not found",
    source_state: "removed",
  });
const updated404 = () =>
  new ApiError(404, "chunk c-1 not found", {
    detail: "chunk c-1 not found",
    source_state: "updated",
  });

beforeEach(() => {
  vi.mocked(api).mockResolvedValue({});
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  setRequestScope("corpus");
});

function rail() {
  return <CitationRail citations={[WIRE_CHUNK_CITE]} activeCiteId={null} onSelect={() => {}} />;
}

/** A point-path citation: it names its document (the wire's `doc_id`). */
const POINT: CitationPoint = {
  cite_id: 1,
  chunk_id: "c-1",
  doc_id: "d-1",
  doc_title: "Synthetic doc",
  page: null,
  char_start: 0,
  char_end: 5,
  visual: false,
};

describe("the shared store's gone state (DEL-7, D-04)", () => {
  it("the sources rail: a 404 reads Source removed or updated, no load error, no dead Open passage", async () => {
    chunkViewMock.mockRejectedValue(missing404());
    inScope("corpus", rail());
    const note = await screen.findByTestId("source-gone");
    expect(note.textContent).toMatch(/^Source removed or updated\./);
    expect(note.textContent).toMatch(/removed, or processed again/);
    expect(screen.queryByText(/could not be loaded/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Open passage" })).toBeNull();
  });

  it("the rail names REMOVED when the server says so", async () => {
    chunkViewMock.mockRejectedValue(removed404());
    inScope("corpus", rail());
    const text = (await screen.findByTestId("source-gone")).textContent ?? "";
    expect(text).toMatch(/^Source removed\./);
    expect(text).toMatch(/administrator removed/);
    expect(text).not.toMatch(/processed again/);
  });

  it("the rail names UPDATED when the server says so (re-ingest in place keeps the document)", async () => {
    chunkViewMock.mockRejectedValue(updated404());
    inScope("corpus", rail());
    const text = (await screen.findByTestId("source-gone")).textContent ?? "";
    expect(text).toMatch(/^Source updated\./);
    expect(text).not.toMatch(/removed this/);
  });

  it("DEL-6's D-6: a cite that names its document sends it in the team corpus, and the 404 it gets names the state", async () => {
    chunkViewMock.mockRejectedValue(removed404());
    inScope("corpus", <CitationRail citations={[POINT]} activeCiteId={null} onSelect={() => {}} />);
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(/^Source removed\./);
    expect(chunkViewMock.mock.calls[0]).toEqual(["c-1", undefined, { docId: "d-1" }]);
  });

  it("a claim row sends its document with its span", async () => {
    chunkViewMock.mockRejectedValue(updated404());
    inScope(
      "corpus",
      <CitationRail citations={[WIRE_CLAIM_ROW_CITE]} activeCiteId={null} onSelect={() => {}} />,
    );
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(/^Source updated\./);
    expect(chunkViewMock.mock.calls[0]).toEqual([
      WIRE_CLAIM_ROW_CITE.ref_id,
      { start: 100, end: 106 },
      { docId: WIRE_CLAIM_ROW_CITE.doc_id },
    ]);
  });

  it("a synthesis chunk cite names no document: its request is unchanged and the words name both states", async () => {
    chunkViewMock.mockRejectedValue(missing404());
    inScope("corpus", rail());
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(
      /^Source removed or updated\./,
    );
    expect(chunkViewMock.mock.calls[0]).toEqual([WIRE_CHUNK_CITE.ref_id]);
  });

  it("control: scope mine never sends a document id (its request stays the one it was, C-C 3.1)", async () => {
    chunkViewMock.mockRejectedValue(missing404());
    inScope("mine", <CitationRail citations={[POINT]} activeCiteId={null} onSelect={() => {}} />);
    await screen.findByTestId("source-gone");
    expect(chunkViewMock.mock.calls[0]).toEqual(["c-1"]);
    expect(goneProbeDocId("d-1", "mine")).toBeUndefined();
    expect(goneProbeDocId("d-1", "corpus")).toBe("d-1");
    expect(goneProbeDocId(null, "corpus")).toBeUndefined();
  });

  it("a 410 is not an answer the server gives: it is an error, never a removal", async () => {
    chunkViewMock.mockRejectedValue(new ApiError(410, "gone", { source_state: "removed" }));
    inScope("corpus", rail());
    expect(await screen.findByText(/could not be loaded/)).toBeTruthy();
    expect(screen.queryByTestId("source-gone")).toBeNull();
  });

  it("control: another failure in the team corpus is still an error, not a removal", async () => {
    chunkViewMock.mockRejectedValue(new ApiError(500, "boom"));
    inScope("corpus", rail());
    expect(await screen.findByText(/could not be loaded: boom/)).toBeTruthy();
    expect(screen.queryByTestId("source-gone")).toBeNull();
  });

  it("control: scope mine keeps its own words even when a state is named (one 404 body there, C-C 3.1)", async () => {
    chunkViewMock.mockRejectedValue(removed404());
    inScope("mine", rail());
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(
      /^Source deleted or updated\. This passage is no longer in your store/,
    );
  });

  it("the passage modal opened from a page's sources says Source removed", async () => {
    chunkViewMock.mockRejectedValue(removed404());
    inScope(
      "corpus",
      <SourcePassageModal
        target={{ kind: "chunk", citeId: 1, chunkId: "c-1", title: "Synthetic doc", docId: "d-1" }}
        onClose={() => {}}
      />,
    );
    expect((await screen.findByTestId("source-gone")).textContent).toMatch(/^Source removed\./);
    expect(screen.queryByText(/could not be loaded/)).toBeNull();
    expect(chunkViewMock.mock.calls[0]).toEqual(["c-1", undefined, { docId: "d-1" }]);
  });

  it("the inspector's passage modal says Source removed or updated", async () => {
    chunkViewMock.mockRejectedValue(missing404());
    inScope(
      "corpus",
      <PassageModal target={{ chunkId: "c-1", title: "Synthetic doc" }} onClose={() => {}} />,
    );
    expect(
      await screen.findByText(
        /Source removed or updated\. This passage is no longer in the knowledge base/,
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/Could not load the passage/)).toBeNull();
    // no document named: the request is the one it was
    expect(chunkViewMock.mock.calls[0]).toEqual(["c-1", undefined]);
  });

  it("a page source's passage modal sends the source's document (team corpus) and names the state", async () => {
    chunkViewMock.mockRejectedValue(removed404());
    inScope(
      "corpus",
      <PassageModal
        target={{
          chunkId: "c-1",
          span: { start: 0, end: 4 },
          title: "Synthetic doc",
          docId: "d-1",
        }}
        onClose={() => {}}
      />,
    );
    expect(await screen.findByText(/Source removed\. An administrator removed/)).toBeTruthy();
    expect(chunkViewMock.mock.calls[0]).toEqual(["c-1", { start: 0, end: 4 }, { docId: "d-1" }]);
  });

  it("a conversation's source card says Source removed or updated in the team corpus", () => {
    const src = { citeN: 4, citation: WIRE_CHUNK_CITE, available: false } as unknown as ConvSource;
    inScope("corpus", <SourceStatus source={src} />);
    expect(screen.getByTestId("source-gone").textContent).toMatch(/Source removed or updated/);
  });
});

describe("the page history marks a revision that cites a source that left the store", () => {
  const PAGE: PageMeta = {
    page_id: "p1",
    kind: "entity",
    entity_id: "e1",
    topic_slug: null,
    title: "Synthetic pump",
    current_rev: 3,
    markdown: "# Synthetic pump\n\nRated 5 units [[c:cluster-1]].",
    generator_version: "synth-v1",
  };
  const rev = (n: number, gone?: number): PageRevisionMeta => ({
    rev: n,
    claim_set_hash: `hash-${n}-abcdefabcdef`,
    generator_version: "synth-v1",
    diff_flagged: false,
    is_current: n === 3,
    created_at: null,
    ...(gone === undefined ? {} : { sources_gone: gone }),
  });

  it("DEL-6's D-7: a kept revision that cites a gone fact or relation reads 'source removed or updated'", () => {
    inScope("corpus", <PageView page={PAGE} revisions={[rev(3, 0), rev(2, 2), rev(1, 1)]} />);
    const rows = screen.getAllByRole("row");
    expect(rows[2].textContent).toMatch(/source removed or updated/);
    expect(rows[3].textContent).toMatch(/source removed or updated/);
    expect(rows[1].textContent).not.toMatch(/source removed/);
  });

  it("control: a revision list without the count (an older server) shows no such badge", () => {
    inScope("corpus", <PageView page={PAGE} revisions={[rev(3), rev(2), rev(1)]} />);
    expect(screen.queryByText(/source removed/)).toBeNull();
  });

  it("control: scope mine keeps its page history as it was (no badge)", () => {
    inScope("mine", <PageView page={PAGE} revisions={[rev(3, 0), rev(2, 2)]} />);
    expect(screen.queryByText(/source removed/)).toBeNull();
  });
});

describe("a marker whose fact left the store (DEL-6's D-8: `gone`)", () => {
  const sources = (gone: boolean | undefined) => ({
    page_id: "p1",
    marker: "claim:k-1",
    sources: [],
    truncated: false,
    ...(gone === undefined ? {} : { gone }),
  });

  it("in the team corpus a gone marker reads Source removed or updated, not 'superseded'", async () => {
    vi.mocked(api).mockResolvedValue(sources(true));
    inScope("corpus", <SourcesDrawer pageId="p1" marker="claim:k-1" onClose={() => {}} />);
    expect(await screen.findByText("Source removed or updated")).toBeTruthy();
    expect(screen.queryByText(/No sources found/)).toBeNull();
  });

  it("control: no rows but not gone (only superseded rows) keeps today's words", async () => {
    vi.mocked(api).mockResolvedValue(sources(false));
    inScope("corpus", <SourcesDrawer pageId="p1" marker="claim:k-1" onClose={() => {}} />);
    expect(await screen.findByText(/No sources found/)).toBeTruthy();
  });

  it("control: scope mine keeps today's words even when gone", async () => {
    vi.mocked(api).mockResolvedValue(sources(true));
    inScope("mine", <SourcesDrawer pageId="p1" marker="claim:k-1" onClose={() => {}} />);
    expect(await screen.findByText(/No sources found/)).toBeTruthy();
    expect(screen.queryByText("Source removed or updated")).toBeNull();
  });
});

describe("the gone-state reader", () => {
  it("reads source_state at the top level (DEL-6's D-6), and nothing else", () => {
    expect(namedSourceState({ source_state: "removed" })).toBe("removed");
    expect(namedSourceState({ source_state: "updated", detail: "x" })).toBe("updated");
    expect(namedSourceState({ detail: { source_state: "updated" } })).toBeNull();
    expect(namedSourceState({ detail: "chunk x not found" })).toBeNull();
    expect(namedSourceState({ source_state: "purged" })).toBeNull();
    expect(namedSourceState(null)).toBeNull();
    expect(namedSourceState("removed")).toBeNull();
  });

  it("only an ApiError 404 is gone; a 410, a plain Error or a 403 is not", () => {
    expect(goneState(new ApiError(404, "x"), "corpus")).toBe("unknown");
    expect(goneState(new ApiError(404, "x"), "mine")).toBe("unknown");
    expect(goneState(new ApiError(410, "x"), "corpus")).toBeNull();
    expect(goneState(new ApiError(410, "x"), "mine")).toBeNull();
    expect(goneState(new ApiError(403, "x"), "corpus")).toBeNull();
    expect(goneState(new Error("not found"), "corpus")).toBeNull();
  });

  it("scope mine keeps its words for every state; the corpus words differ per state", () => {
    const mine = new Set(
      ["removed", "updated", "unknown"].map((s) => goneCopy(s as never, "mine").title),
    );
    expect([...mine]).toEqual(["Source deleted or updated"]);
    expect(goneCopy("removed", "corpus").title).toBe("Source removed");
    expect(goneCopy("updated", "corpus").title).toBe("Source updated");
    expect(goneCopy("unknown", "corpus").title).toBe("Source removed or updated");
    expect(revisionSourceLabel(2)).toBe("source removed or updated");
    expect(revisionSourceLabel(0)).toBeNull();
    expect(revisionSourceLabel(undefined)).toBeNull();
  });
});
