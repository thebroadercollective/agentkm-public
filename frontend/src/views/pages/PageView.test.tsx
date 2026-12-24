import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type {
  EntityDetail,
  EntityGraph as EntityGraphPayload,
  EntityTension,
} from "../../api/types";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    api: vi.fn(),
    getEntity: vi.fn(),
    getEntityTensions: vi.fn(),
    getEntityGraph: vi.fn(),
    searchEntities: vi.fn(),
    chunkView: vi.fn(),
  };
});
import {
  api,
  getEntity,
  getEntityGraph,
  getEntityTensions,
  searchEntities,
  chunkView,
} from "../../api/client";

import { PageView } from "./PageView";

const apiMock = vi.mocked(api);
const getEntityMock = vi.mocked(getEntity);
const getEntityTensionsMock = vi.mocked(getEntityTensions);
const getEntityGraphMock = vi.mocked(getEntityGraph);
const chunkViewMock = vi.mocked(chunkView);
const searchEntitiesMock = vi.mocked(searchEntities);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const EMPTY_GRAPH: EntityGraphPayload = { nodes: [], edges: [], truncated: false };

const ENTITY_PAGE = {
  page_id: "p-1",
  kind: "entity",
  entity_id: "e-1",
  topic_slug: null,
  title: "Valve ЗД-25",
  current_rev: 2,
  // Real synth markdown always starts with `# {title}` (km/synth/entity_page.py:138)
  // — kept here to exercise the presentational component's stripping end-to-end.
  markdown:
    "# Valve ЗД-25\n\n## Properties\n\nRated pressure 5 MPa [[c:cluster-1]].\n\n- → [[Coupling Bracket]]",
  generator_version: "synth-v1",
};

const TOPIC_PAGE = {
  page_id: "p-2",
  kind: "topic",
  entity_id: null,
  topic_slug: "corrosion-resistance",
  title: "Corrosion resistance",
  current_rev: 1,
  markdown: "# Corrosion resistance\n\n## Passivation\n\nSummary text.",
  generator_version: "synth-v1",
};

const REVS = [
  {
    rev: 2,
    claim_set_hash: "hash-two",
    generator_version: "synth-v1",
    diff_flagged: false,
    is_current: true,
    created_at: "2026-07-10T00:00:00Z",
  },
  {
    rev: 1,
    claim_set_hash: "hash-one",
    generator_version: "synth-v1",
    diff_flagged: false,
    is_current: false,
    created_at: "2026-07-01T00:00:00Z",
  },
];

const ENTITY_DETAIL: EntityDetail = {
  entity_id: "e-1",
  canonical_name: "Valve ЗД-25",
  entity_class: "instance",
  entity_type: "valve",
  description: "A pressure relief valve.",
  identifiers: {},
  claim_count: 14,
  status: "active",
  page_id: "p-1",
};

const TENSIONS: EntityTension[] = [
  {
    tension_id: "t-1",
    ttype: "hard",
    status: "open",
    visibility: "user",
    impact: 0.82,
    entity_ids: ["e-1"],
    engine_rationale: "Rated pressure disagrees across two manuals.",
    created_at: "2026-07-05T00:00:00Z",
  },
];

function LocationDisplay() {
  const location = useLocation();
  return <p data-testid="location">{location.pathname}</p>;
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <LocationDisplay />
      <Routes>
        <Route path="/pages/:id" element={<PageView />} />
        <Route path="/pages/:id/diff" element={<p>diff-route</p>} />
        <Route path="/browse" element={<p>browse-route</p>} />
        <Route path="/entities/:id" element={<p>entity-route</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

const SOURCES = {
  page_id: "p-1",
  marker: "c:cluster-1",
  truncated: false,
  sources: [
    {
      claim_id: "cl-1",
      cluster_id: "cluster-1",
      primary: true,
      advisory: false,
      doc_id: "d-1",
      doc_title: "Valve datasheet",
      chunk_id: "ch-1",
      span_start: 10,
      span_end: 30,
      excerpt: "rated pressure is 5 MPa",
      language: "en",
      page: 3,
    },
    {
      claim_id: "cl-2",
      cluster_id: "cluster-1",
      primary: false,
      advisory: true,
      doc_id: "d-2",
      doc_title: "Maintenance manual",
      chunk_id: "ch-2",
      span_start: 0,
      span_end: 5,
      excerpt: "5 MPa",
      language: "ru",
      page: null,
    },
  ],
};

function apiRouter(page: typeof ENTITY_PAGE | typeof TOPIC_PAGE) {
  return (path: string) => {
    if (path.includes("/sources?")) return Promise.resolve(SOURCES);
    if (path.endsWith("/revisions")) return Promise.resolve(REVS);
    return Promise.resolve(page);
  };
}

describe("PageView route", () => {
  it("shows a spinner while loading", () => {
    apiMock.mockImplementation(() => new Promise(() => {})); // never resolves
    renderAt("/pages/p-1");
    expect(screen.getByRole("status", { name: "Loading page" })).toBeTruthy();
  });

  it("renders an entity page: header, markdown body, tensions and graph panel", async () => {
    apiMock.mockImplementation(apiRouter(ENTITY_PAGE));
    getEntityMock.mockResolvedValue(ENTITY_DETAIL);
    getEntityTensionsMock.mockResolvedValue(TENSIONS);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);

    renderAt("/pages/p-1");

    expect(await screen.findByRole("heading", { name: "Valve ЗД-25" })).toBeTruthy();
    expect(screen.getByText("instance")).toBeTruthy(); // entity_class badge
    expect(screen.getByText("valve")).toBeTruthy(); // entity_type badge
    expect(screen.getByText("A pressure relief valve.")).toBeTruthy();
    expect(screen.getByText(/Rated pressure 5 MPa/)).toBeTruthy();
    expect(screen.getByText(/Rated pressure disagrees/)).toBeTruthy(); // tension row
    await waitFor(() => expect(getEntityGraphMock).toHaveBeenCalledWith("e-1", 1));
  });

  it("renders a topic page with no entity header, no graph, no tensions", async () => {
    apiMock.mockImplementation(apiRouter(TOPIC_PAGE));

    renderAt("/pages/p-2");

    expect(await screen.findByRole("heading", { name: "Corrosion resistance" })).toBeTruthy();
    expect(screen.getByText("No neighborhood graph")).toBeTruthy();
    expect(screen.getByText("No tensions")).toBeTruthy();
    expect(getEntityMock).not.toHaveBeenCalled();
    expect(getEntityTensionsMock).not.toHaveBeenCalled();
  });

  it("shows an empty state when an entity page has no open tensions", async () => {
    apiMock.mockImplementation(apiRouter(ENTITY_PAGE));
    getEntityMock.mockResolvedValue(ENTITY_DETAIL);
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);

    renderAt("/pages/p-1");

    expect(await screen.findByText("No open tensions")).toBeTruthy();
  });

  it("shows 'Page not found' on a 404", async () => {
    apiMock.mockRejectedValue(new ApiError(404, "unknown page"));
    renderAt("/pages/missing");
    expect(await screen.findByText("Page not found")).toBeTruthy();
  });

  it("shows 'Access denied' on a 403", async () => {
    apiMock.mockRejectedValue(new ApiError(403, "forbidden"));
    renderAt("/pages/p-1");
    expect(await screen.findByText("Access denied")).toBeTruthy();
  });

  it("shows a retry action on a generic fetch error", async () => {
    apiMock.mockRejectedValue(new Error("network down"));
    renderAt("/pages/p-1");
    expect(await screen.findByText("Could not load this page")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("clicking a revision's diff link navigates to the diff route", async () => {
    apiMock.mockImplementation(apiRouter(ENTITY_PAGE));
    getEntityMock.mockResolvedValue(ENTITY_DETAIL);
    getEntityTensionsMock.mockResolvedValue(TENSIONS);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);

    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: /diff vs current/ }));
    expect(await screen.findByText("diff-route")).toBeTruthy();
    expect(screen.getByTestId("location").textContent).toBe("/pages/p-1/diff");
  });

  it("clicking a wiki-link resolves the entity name and navigates to its page", async () => {
    apiMock.mockImplementation(apiRouter(ENTITY_PAGE));
    getEntityMock.mockImplementation((entityId: string) =>
      entityId === "e-1"
        ? Promise.resolve(ENTITY_DETAIL)
        : Promise.resolve({
            ...ENTITY_DETAIL,
            entity_id: "e-2",
            canonical_name: "Coupling Bracket",
            page_id: "p-3",
          }),
    );
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
    searchEntitiesMock.mockResolvedValue([
      {
        entity_id: "e-2",
        canonical_name: "Coupling Bracket",
        entity_class: "instance",
        entity_type: "bracket",
        claim_count: 3,
      },
    ]);

    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));

    await waitFor(() =>
      expect(searchEntitiesMock).toHaveBeenCalledWith({ q: "Coupling Bracket", limit: 100 }),
    );
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/pages/p-3"));
  });

  it.each([
    ["only a longer name", ["Coupling Bracket Bolt"]],
    ["two entities of that name", ["Coupling Bracket", "Coupling Bracket"]],
    ["nothing", []],
  ])("a wiki-link that finds %s opens the search, never a guess", async (_what, names) => {
    apiMock.mockImplementation(apiRouter(ENTITY_PAGE));
    getEntityMock.mockResolvedValue(ENTITY_DETAIL);
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
    searchEntitiesMock.mockResolvedValue(
      names.map((canonical_name, i) => ({
        entity_id: `x-${i}`,
        canonical_name,
        entity_class: "instance",
        entity_type: "bracket",
        claim_count: 1,
      })),
    );
    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/browse"));
  });

  const LINKED = "0a000000-0000-4000-8000-00000000000a";
  const KEPT = "0b000000-0000-4000-8000-00000000000b";
  const other = (over: object) => ({ ...ENTITY_DETAIL, entity_id: LINKED, page_id: null, ...over });
  it.each([
    ["its page", { [LINKED]: other({ page_id: "p-3" }) }, "/pages/p-3"],
    ["its plain view (retired, or no page)", { [LINKED]: other({}) }, `/entities/${LINKED}`],
    [
      "the page of the one it was merged into",
      {
        [LINKED]: other({ status: "merged", survivor_id: KEPT }),
        [KEPT]: other({ entity_id: KEPT, page_id: "p-4" }),
      },
      "/pages/p-4",
    ],
    ["nothing, and says so: merged into none", { [LINKED]: other({ status: "merged" }) }, null],
    ["nothing, and says so: gone", {}, null],
  ])(
    "a link that carries the id opens %s, and never searches the name",
    async (_what, known, to) => {
      const known_ = known as Record<string, EntityDetail>;
      apiMock.mockImplementation(
        apiRouter({ ...ENTITY_PAGE, markdown: `- → [[${LINKED}|Coupling Bracket]]` }),
      );
      getEntityMock.mockImplementation((entityId: string) => {
        if (entityId === "e-1") return Promise.resolve(ENTITY_DETAIL);
        const found = known_[entityId];
        return found ? Promise.resolve(found) : Promise.reject(new ApiError(404, "unknown entity"));
      });
      getEntityTensionsMock.mockResolvedValue([]);
      getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
      searchEntitiesMock.mockClear();

      renderAt("/pages/p-1");
      await screen.findByRole("heading", { name: "Valve ЗД-25" });
      fireEvent.click(screen.getByRole("button", { name: "[1]" }));

      if (to) await waitFor(() => expect(screen.getByTestId("location").textContent).toBe(to));
      else {
        expect(
          await screen.findByText("“Coupling Bracket” is no longer in the knowledge base."),
        ).toBeTruthy();
        expect(screen.getByTestId("location").textContent).toBe("/pages/p-1");
      }
      expect(searchEntitiesMock).not.toHaveBeenCalled();
    },
  );

  it("a wiki-link to an entity without a page opens its plain view", async () => {
    apiMock.mockImplementation(apiRouter(ENTITY_PAGE));
    getEntityMock.mockImplementation((entityId: string) =>
      Promise.resolve(
        entityId === "e-1" ? ENTITY_DETAIL : { ...ENTITY_DETAIL, entity_id: "e-2", page_id: null },
      ),
    );
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
    searchEntitiesMock.mockResolvedValue([
      {
        entity_id: "e-2",
        canonical_name: "Coupling Bracket",
        entity_class: "instance",
        entity_type: "bracket",
        claim_count: 1,
      },
    ]);
    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));
    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/entities/e-2"));
  });

  it("a page that was taken off leads to the entity's plain view and keeps its history", async () => {
    apiMock.mockImplementation(
      apiRouter({
        ...ENTITY_PAGE,
        current_rev: 0,
        markdown: null,
      } as unknown as typeof ENTITY_PAGE),
    );
    getEntityMock.mockResolvedValue({ ...ENTITY_DETAIL, page_id: null });
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
    renderAt("/pages/p-1");
    expect(await screen.findByText("No published revision yet.")).toBeTruthy();
    expect(screen.getByRole("table", { name: "Revisions" })).toBeTruthy();
    fireEvent.click(screen.getByRole("link", { name: "See what the documents say about it" }));
    expect(screen.getByTestId("location").textContent).toBe("/entities/e-1");
  });

  async function openDrawer() {
    apiMock.mockImplementation(apiRouter(ENTITY_PAGE));
    getEntityMock.mockResolvedValue(ENTITY_DETAIL);
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
  }

  it("clicking [source] opens the Sources drawer and requests the marker's sources", async () => {
    await openDrawer();
    expect(await screen.findByRole("dialog", { name: "Sources" })).toBeTruthy();
    expect(await screen.findByText("Valve datasheet")).toBeTruthy();
    expect(screen.getByText("Maintenance manual")).toBeTruthy();
    expect(screen.getByText("primary")).toBeTruthy();
    expect(screen.getByText("advisory")).toBeTruthy();
    expect(apiMock).toHaveBeenCalledWith("/pages/p-1/sources?marker=c%3Acluster-1");
  });

  it("'Open passage' opens the chunk view with the cited span", async () => {
    chunkViewMock.mockResolvedValue({
      text: "The rated pressure is 5 MPa at 20 C.",
      char_start: 4,
      char_end: 27,
      doc_id: "d-1",
      doc_title: "Valve datasheet",
      page: 3,
      language: "en",
      visual: false,
      page_image_url: null,
    });
    await openDrawer();
    await screen.findByText("Valve datasheet");
    fireEvent.click(screen.getAllByRole("button", { name: "Open passage" })[0]);
    // W11-DEL D-04 (DEL-6's D-6): in the team corpus the source's document goes with the request
    await waitFor(() =>
      expect(chunkViewMock).toHaveBeenCalledWith("ch-1", { start: 10, end: 30 }, { docId: "d-1" }),
    );
    expect(await screen.findByText("rated pressure is 5 MPa", { selector: "mark" })).toBeTruthy();
  });

  // Session 138 lane L-FIX (review M5): replaces "'Open document' opens the chunk without a span" — there is no
  // document route, so no row offers "Open document" (it opened a passage under a document's name).
  it("offers no 'Open document' action until a document route exists", async () => {
    await openDrawer();
    await screen.findByText("Valve datasheet");
    expect(screen.queryByRole("button", { name: "Open document" })).toBeNull();
    expect(screen.queryByText(/Open document/)).toBeNull();
    expect(screen.getAllByRole("button", { name: "Open passage" }).length).toBeGreaterThan(0);
  });

  it("shows a quiet 'not available yet' state while the sources route is not deployed (404)", async () => {
    apiMock.mockImplementation((path: string) =>
      path.includes("/sources?")
        ? Promise.reject(new ApiError(404, "not found"))
        : apiRouter(ENTITY_PAGE)(path),
    );
    getEntityMock.mockResolvedValue(ENTITY_DETAIL);
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
    expect(await screen.findByText("Sources are not available yet")).toBeTruthy();
  });

  it("shows an error state when the sources request fails, and 'No sources found' when empty", async () => {
    apiMock.mockImplementation((path: string) =>
      path.includes("/sources?") ? Promise.reject(new Error("boom")) : apiRouter(ENTITY_PAGE)(path),
    );
    getEntityMock.mockResolvedValue(ENTITY_DETAIL);
    getEntityTensionsMock.mockResolvedValue([]);
    getEntityGraphMock.mockResolvedValue(EMPTY_GRAPH);
    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
    expect(await screen.findByText("Could not load sources")).toBeTruthy();
    cleanup();
    apiMock.mockImplementation((path: string) =>
      path.includes("/sources?")
        ? Promise.resolve({ ...SOURCES, sources: [] })
        : apiRouter(ENTITY_PAGE)(path),
    );
    renderAt("/pages/p-1");
    await screen.findByRole("heading", { name: "Valve ЗД-25" });
    fireEvent.click(screen.getByRole("button", { name: "[source]" }));
    expect(await screen.findByText("No sources found")).toBeTruthy();
  });
});
