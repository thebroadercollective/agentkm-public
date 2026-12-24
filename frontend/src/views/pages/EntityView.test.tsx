// s147-noview: the plain view of an entity without a page. Every name and text is made up.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { EntityView as EntityViewData, ViewFactSource } from "../../api/types";

vi.mock("../../api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/client")>()),
  getEntity: vi.fn(),
  getEntityView: vi.fn(),
  getEntityTensions: vi.fn(),
  getEntityGraph: vi.fn(),
  chunkView: vi.fn(),
}));
import {
  chunkView,
  getEntity,
  getEntityGraph,
  getEntityTensions,
  getEntityView,
} from "../../api/client";
import { EntityView } from "./EntityView";

const viewMock = vi.mocked(getEntityView);
const entityMock = vi.mocked(getEntity);
const chunkMock = vi.mocked(chunkView);
const graphMock = vi.mocked(getEntityGraph);

const at = { doc_id: "d-1", doc_title: "manual.pdf", chunk_id: "ch-1" };
function src(n: number, over: Partial<ViewFactSource> = {}): ViewFactSource {
  return {
    ...at,
    span_start: 1000 + n,
    span_end: 1010 + n,
    quote: `Quote ${n}.`,
    claim_id: `cl-${n}`,
    language: "en",
    advisory: false,
    ...over,
  };
}

const VIEW: EntityViewData = {
  entity_id: "e-1",
  canonical_name: "Zorblatt pump",
  entity_class: "instance",
  entity_type: "product",
  page_id: null,
  past_page_id: null,
  names: [{ ...at, name: "Zorblatt Mk2", span_start: 1028, span_end: 1040 }],
  names_truncated: false,
  facts: [
    {
      property: "pressure",
      value: "5 bar",
      language: "en",
      advisory: false,
      negative_note: null,
      sources: [src(1, { display_title: "The Pump Manual" }), src(2, { advisory: true })],
    },
    {
      property: "seal",
      value: "ممنوع",
      language: "fa",
      advisory: true,
      negative_note: "گزاره منفی، منبع را ببینید",
      sources: [src(3, { advisory: true, language: "fa" })],
    },
  ],
  facts_truncated: false,
  relations: [
    {
      predicate: "uses",
      direction: "out",
      other_id: "e-2",
      other_name: "Quellix seal",
      sources: [{ ...at, span_start: 1028, span_end: 1060, quote: "It uses the Quellix seal." }],
    },
  ],
  relations_truncated: false,
  documents: [{ ...at, span_start: null, span_end: null, passages: 2 }],
  documents_truncated: false,
};

function Where() {
  return <p data-testid="location">{useLocation().pathname}</p>;
}

function renderAt(path = "/entities/e-1") {
  return render(
    <MemoryRouter initialEntries={["/browse", path]} initialIndex={1}>
      <Where />
      <Routes>
        <Route path="/entities/:id" element={<EntityView />} />
        <Route path="/pages/:id" element={<p>page-route</p>} />
        <Route path="/browse" element={<p>browse-route</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  viewMock.mockResolvedValue(VIEW);
  vi.mocked(getEntityTensions).mockResolvedValue([]);
  graphMock.mockResolvedValue({ nodes: [], edges: [], truncated: false });
  chunkMock.mockReturnValue(new Promise(() => {}));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("EntityView (an entity without a page)", () => {
  it("says that no page was written and that this is a list from the documents", async () => {
    renderAt();
    expect(await screen.findByRole("heading", { name: "Zorblatt pump" })).toBeTruthy();
    expect(screen.getByText(/No page has been written for this entity/).textContent).toContain(
      "This is a list taken directly from the documents.",
    );
    expect(screen.getByText("instance")).toBeTruthy();
    expect(screen.getByText("product")).toBeTruthy();
  });

  it("shows each fact with its marks, and marks an unconfirmed source beside a confirmed one", async () => {
    renderAt();
    const table = await screen.findByRole("table", { name: "Properties" });
    const [, confirmed, denied] = within(table).getAllByRole("row");
    const value = (row: HTMLElement) => within(row).getAllByRole("cell")[1];
    expect(value(confirmed).textContent).toBe("5 bar");
    const [first, second] = within(confirmed).getAllByRole("listitem");
    expect(first.textContent).not.toContain("advisory");
    expect(second.textContent).toContain("advisory");
    expect(value(denied).textContent).toBe("ممنوع — گزاره منفی، منبع را ببینید advisory");
    const text = within(value(denied)).getByText("ممنوع");
    expect([text.getAttribute("dir"), text.getAttribute("lang")]).toEqual(["auto", "fa"]);
  });

  it("opens a fact, a spelling and a document at the exact passage", async () => {
    renderAt();
    const table = await screen.findByRole("table", { name: "Properties" });
    fireEvent.click(within(table).getAllByRole("button", { name: "Open passage" })[0]);
    await waitFor(() =>
      expect(chunkMock).toHaveBeenLastCalledWith(
        "ch-1",
        { start: 1001, end: 1011 },
        { docId: "d-1" },
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Zorblatt Mk2" }));
    await waitFor(() =>
      expect(chunkMock).toHaveBeenLastCalledWith(
        "ch-1",
        { start: 1028, end: 1040 },
        { docId: "d-1" },
      ),
    );
    const docs = screen.getByRole("region", { name: "Documents" });
    expect(docs.textContent).toContain("2 passages");
    fireEvent.click(within(docs).getByRole("button", { name: "Open passage" }));
    await waitFor(() =>
      expect(chunkMock).toHaveBeenLastCalledWith("ch-1", undefined, { docId: "d-1" }),
    );
  });

  it("links a relation to the other entity", async () => {
    renderAt();
    const link = await screen.findByRole("link", { name: "Quellix seal" });
    expect(link.getAttribute("href")).toBe("/entities/e-2");
    expect(screen.getByText("It uses the Quellix seal.")).toBeTruthy();
  });

  it("a graph node opens the page it has, or its own plain view", async () => {
    const node = { entity_class: "instance", entity_type: "product", claim_count: 1 };
    graphMock.mockResolvedValue({
      nodes: [
        { ...node, entity_id: "e-1", canonical_name: "Zorblatt pump", has_page: false },
        { ...node, entity_id: "e-3", canonical_name: "Bare node", has_page: false },
      ],
      edges: [],
      truncated: false,
    });
    entityMock.mockResolvedValue({ entity_id: "e-3", page_id: null } as never);
    renderAt();
    fireEvent.click(await screen.findByRole("button", { name: /^Bare node/ }));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/entities/e-3"));
    expect(viewMock).toHaveBeenLastCalledWith("e-3");
  });

  it("goes to the page of an entity that has one", async () => {
    viewMock.mockResolvedValue({ ...VIEW, page_id: "p-1" });
    renderAt();
    expect(await screen.findByText("page-route")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/pages/p-1");
  });

  it("an entity whose page was taken off says so and links to the kept versions", async () => {
    viewMock.mockResolvedValue({ ...VIEW, past_page_id: "p-9" });
    renderAt();
    const link = await screen.findByRole("link", { name: "History of its page" });
    expect(link.getAttribute("href")).toBe("/pages/p-9");
    expect(screen.queryByText(/No page has been written/)).toBeNull();
  });

  it("says what is empty, what was cut, and folds a long list of sources", async () => {
    viewMock.mockResolvedValue({
      ...VIEW,
      names: [],
      relations: [],
      documents: [],
      facts: [{ ...VIEW.facts[0], sources: [1, 2, 3, 4, 5].map((n) => src(n)) }],
      facts_truncated: true,
    });
    renderAt();
    const facts = await screen.findByRole("region", { name: "Properties" });
    expect(facts.textContent).toContain("More exist than are listed.");
    expect(within(facts).getByText("2 more passages")).toBeTruthy();
    expect(screen.getByText("No relations to other entities are recorded.")).toBeTruthy();
    expect(screen.getByText("No document names it now.")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Also written as" })).toBeNull();
    cleanup();
    viewMock.mockResolvedValue({ ...VIEW, facts: [] });
    renderAt();
    expect(await screen.findByText("No facts about it are recorded.")).toBeTruthy();
  });

  it.each([
    [404, "Entity not found"],
    [410, "This entry was merged into another entity"],
    [403, "Access denied"],
    [500, "Could not load this entity"],
  ])("a %i says %s", async (status, title) => {
    viewMock.mockRejectedValue(new ApiError(status, "x"));
    renderAt();
    expect(await screen.findByText(title)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Back to Browse" }));
    expect(screen.getByText("browse-route")).toBeTruthy();
  });
});
