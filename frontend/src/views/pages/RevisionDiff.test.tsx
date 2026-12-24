import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn() };
});
import { api } from "../../api/client";

import { RevisionDiff } from "./RevisionDiff";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const PAGE = {
  page_id: "p-1",
  kind: "entity",
  entity_id: "e-1",
  topic_slug: null,
  title: "Valve ЗД-25",
  current_rev: 2,
  markdown: "## Properties",
  generator_version: "synth-v1",
};

const REVS = [
  {
    rev: 2,
    claim_set_hash: "h2",
    generator_version: "synth-v1",
    diff_flagged: false,
    is_current: true,
    created_at: null,
  },
  {
    rev: 1,
    claim_set_hash: "h1",
    generator_version: "synth-v1",
    diff_flagged: false,
    is_current: false,
    created_at: null,
  },
];

const DIFF = {
  page_id: "p-1",
  from_rev: 1,
  to_rev: 2,
  hunks: [
    { tag: "equal" as const, a_start: 0, b_start: 0, a: ["# Foo"], b: ["# Foo"] },
    { tag: "insert" as const, a_start: 1, b_start: 1, a: [], b: ["new line"] },
  ],
};

function routedApi(overrides: { diff?: unknown } = {}) {
  return (path: string) => {
    if (path.includes("/diff")) {
      if (overrides.diff === "404") return Promise.reject(new ApiError(404, "unknown revision"));
      return Promise.resolve(overrides.diff ?? DIFF);
    }
    if (path.endsWith("/revisions")) return Promise.resolve(REVS);
    return Promise.resolve(PAGE);
  };
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/pages/:id/diff" element={<RevisionDiff />} />
        <Route path="/pages/:id" element={<p>page-route</p>} />
        <Route path="/browse" element={<p>browse-route</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("RevisionDiff route", () => {
  it("shows a spinner while loading", () => {
    apiMock.mockImplementation(() => new Promise(() => {}));
    renderAt("/pages/p-1/diff?from=1&to=2");
    expect(screen.getByRole("status", { name: "Loading diff" })).toBeTruthy();
  });

  it("renders the diff when from/to are given", async () => {
    apiMock.mockImplementation(routedApi());
    renderAt("/pages/p-1/diff?from=1&to=2");
    expect(await screen.findByText("new line")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "rev 1" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "rev 2" })).toBeTruthy();
  });

  it("shows a revision picker when from/to are missing", async () => {
    apiMock.mockImplementation(routedApi());
    renderAt("/pages/p-1/diff");
    expect(await screen.findByText("Pick two revisions to compare")).toBeTruthy();
    expect(screen.getByLabelText("From")).toBeTruthy();
    expect(screen.getByLabelText("To")).toBeTruthy();
  });

  it("picking from and to via the selects loads the diff", async () => {
    apiMock.mockImplementation(routedApi());
    renderAt("/pages/p-1/diff");
    await screen.findByText("Pick two revisions to compare");

    fireEvent.change(screen.getByLabelText("From"), { target: { value: "1" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2" } });

    expect(await screen.findByText("new line")).toBeTruthy();
  });

  it("keeps the revision picker mounted with an inline error when the diff endpoint 404s (stale/unknown revision)", async () => {
    apiMock.mockImplementation(routedApi({ diff: "404" }));
    renderAt("/pages/p-1/diff?from=1&to=2");
    expect(await screen.findByText("Revision not found")).toBeTruthy();
    // Recoverable: the picker (and its options) must still be usable, not replaced by a
    // full-screen "page not found" state.
    expect(screen.queryByText("Page or revision not found")).toBeNull();
    expect(screen.getByLabelText("From")).toBeTruthy();
    expect(screen.getByLabelText("To")).toBeTruthy();
    expect(screen.getAllByRole("option", { name: "rev 1" }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("option", { name: "rev 2 (current)" }).length).toBeGreaterThan(0);
  });

  it("still shows the full-screen not-found state when the page itself doesn't exist", async () => {
    apiMock.mockImplementation((path: string) => {
      if (path.endsWith("/p-1") || path.endsWith("/revisions")) {
        return Promise.reject(new ApiError(404, "no such page"));
      }
      return Promise.resolve(DIFF);
    });
    renderAt("/pages/p-1/diff?from=1&to=2");
    expect(await screen.findByText("Page or revision not found")).toBeTruthy();
    expect(screen.queryByLabelText("from")).toBeNull();
  });

  it("shows 'Access denied' on a 403", async () => {
    apiMock.mockRejectedValue(new ApiError(403, "forbidden"));
    renderAt("/pages/p-1/diff?from=1&to=2");
    expect(await screen.findByText("Access denied")).toBeTruthy();
  });

  it("shows a retry action on a generic fetch error", async () => {
    apiMock.mockRejectedValue(new Error("network down"));
    renderAt("/pages/p-1/diff?from=1&to=2");
    expect(await screen.findByText("Could not load the diff")).toBeTruthy();
  });

  it("shows the page's title in the back-link", async () => {
    apiMock.mockImplementation(routedApi());
    renderAt("/pages/p-1/diff?from=1&to=2");
    expect(await screen.findByRole("link", { name: /Valve ЗД-25/ })).toBeTruthy();
  });

  it("shows an empty-diff notice when the two chosen revisions are identical", async () => {
    apiMock.mockImplementation(
      routedApi({
        diff: {
          page_id: "p-1",
          from_rev: 2,
          to_rev: 2,
          hunks: [{ tag: "equal", a_start: 0, b_start: 0, a: ["x"], b: ["x"] }],
        },
      }),
    );
    renderAt("/pages/p-1/diff?from=2&to=2");
    expect(await screen.findByText("No differences")).toBeTruthy();
  });
});
