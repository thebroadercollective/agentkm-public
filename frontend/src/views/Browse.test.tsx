import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import type { EntityDetail, EntitySearchHit } from "../api/types";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, searchEntities: vi.fn(), getEntity: vi.fn() };
});
import { getEntity, searchEntities } from "../api/client";

import { Browse } from "./Browse";

const searchEntitiesMock = vi.mocked(searchEntities);
const getEntityMock = vi.mocked(getEntity);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const HITS: EntitySearchHit[] = [
  {
    entity_id: "e-1",
    canonical_name: "Valve ЗД-25",
    entity_class: "instance",
    entity_type: "valve",
    claim_count: 14,
  },
  {
    entity_id: "e-2",
    canonical_name: "GOST 19807",
    entity_class: "reference",
    entity_type: "standard",
    claim_count: 3,
  },
];

function LocationDisplay() {
  const location = useLocation();
  return <p data-testid="location">{location.pathname}</p>;
}

function renderBrowse(at = "/browse") {
  return render(
    <MemoryRouter initialEntries={[at]}>
      <LocationDisplay />
      <Routes>
        <Route path="/browse" element={<Browse />} />
        <Route path="/pages/:id" element={<p>page-route</p>} />
        <Route path="/entities/:id" element={<p>entity-route</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("Browse", () => {
  it("shows a spinner while the initial search is in flight", () => {
    searchEntitiesMock.mockImplementation(() => new Promise(() => {}));
    renderBrowse();
    return waitFor(() =>
      expect(screen.getByRole("status", { name: "Searching entities" })).toBeTruthy(),
    );
  });

  it("opens with the search a link names", async () => {
    searchEntitiesMock.mockResolvedValue(HITS);
    renderBrowse("/browse?q=Valve%20%26%20Co");
    await waitFor(() =>
      expect(searchEntitiesMock).toHaveBeenCalledWith({
        q: "Valve & Co",
        entity_class: undefined,
        limit: 50,
      }),
    );
    expect(searchEntitiesMock).toHaveBeenCalledTimes(1);
  });

  it("lists results on load (empty query = list all, active, claim_count DESC per backend)", async () => {
    searchEntitiesMock.mockResolvedValue(HITS);
    renderBrowse();
    expect(await screen.findByText("Valve ЗД-25")).toBeTruthy();
    expect(screen.getByText("GOST 19807")).toBeTruthy();
    await waitFor(() =>
      expect(searchEntitiesMock).toHaveBeenCalledWith({
        q: undefined,
        entity_class: undefined,
        limit: 50,
      }),
    );
  });

  it("shows an empty state when the search returns no hits", async () => {
    searchEntitiesMock.mockResolvedValue([]);
    renderBrowse();
    expect(await screen.findByText("No entities found")).toBeTruthy();
  });

  it("shows an error state with a retry action on failure", async () => {
    searchEntitiesMock.mockRejectedValue(new Error("network down"));
    renderBrowse();
    expect(await screen.findByText("Could not load entities")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("shows an access-denied state on 403", async () => {
    searchEntitiesMock.mockRejectedValue(new ApiError(403, "forbidden"));
    renderBrowse();
    expect(await screen.findByText("Access denied")).toBeTruthy();
  });

  it("debounces re-search as the query changes", async () => {
    searchEntitiesMock.mockResolvedValue(HITS);
    renderBrowse();
    await screen.findByText("Valve ЗД-25");
    searchEntitiesMock.mockClear();

    fireEvent.change(screen.getByLabelText("search"), { target: { value: "valve" } });
    await waitFor(() =>
      expect(searchEntitiesMock).toHaveBeenCalledWith({
        q: "valve",
        entity_class: undefined,
        limit: 50,
      }),
    );
  });

  it("clicking a result resolves the entity's page and navigates there", async () => {
    searchEntitiesMock.mockResolvedValue(HITS);
    getEntityMock.mockResolvedValue({
      entity_id: "e-1",
      canonical_name: "Valve ЗД-25",
      entity_class: "instance",
      entity_type: "valve",
      description: null,
      identifiers: {},
      claim_count: 14,
      status: "active",
      page_id: "p-1",
    } satisfies EntityDetail);

    renderBrowse();
    fireEvent.click(await screen.findByText("Valve ЗД-25"));

    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/pages/p-1"));
  });

  it("clicking a result without a page opens its plain view", async () => {
    searchEntitiesMock.mockResolvedValue(HITS);
    getEntityMock.mockResolvedValue({
      entity_id: "e-2",
      canonical_name: "GOST 19807",
      entity_class: "reference",
      entity_type: "standard",
      description: null,
      identifiers: {},
      claim_count: 3,
      status: "active",
      page_id: null,
    } satisfies EntityDetail);

    renderBrowse();
    fireEvent.click(await screen.findByText("GOST 19807"));

    await waitFor(() => expect(screen.getByTestId("location").textContent).toBe("/entities/e-2"));
  });
});

describe("Browse entity names (Farsi DESIGN §2.10 item 3)", () => {
  it("renders each entity name dir=auto", async () => {
    searchEntitiesMock.mockResolvedValue(HITS);
    renderBrowse();
    const name = await screen.findByText("Valve ЗД-25");
    expect(name.getAttribute("dir")).toBe("auto");
  });
});
