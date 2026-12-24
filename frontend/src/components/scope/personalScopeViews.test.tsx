// PUS-P5-X4 (session 142 lane E-UI): in scope `mine` the store's owner has his own Review and Tensions views and a
// My documents entry, whatever his corpus role; the entity split exists in scope `mine` only.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "../../App";
import { ApiError } from "../../api/client";
import { SCOPE_HEADER, getRequestScope, setRequestScope } from "../../api/scope";
import { storeView } from "../../api/storeFixtures";
import type { UserCtx } from "../../api/types";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn(), getEntity: vi.fn() };
});
vi.mock("../../api/store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/store")>();
  return { ...actual, getMyStore: vi.fn(), listEntityMerges: vi.fn(), splitEntity: vi.fn() };
});
import { api, getEntity } from "../../api/client";
import * as storeApi from "../../api/store";

import { EntitySplit } from "./EntitySplit";
import { StaticScopeProvider } from "./ScopeContext";

const apiMock = vi.mocked(api);
const store = vi.mocked(storeApi);
const PLAIN: UserCtx = {
  user_id: "u-plain",
  display: "Pat Synthetic",
  role: "user",
  can_adjudicate: false,
};

beforeEach(() => {
  apiMock.mockImplementation(async (path: string) => {
    if (path === "/auth/me") return PLAIN;
    return [];
  });
  store.getMyStore.mockResolvedValue(storeView());
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  setRequestScope("corpus");
  window.sessionStorage.clear();
});

describe("the rail in scope mine (a plain user who owns a store)", () => {
  it("team corpus: no Review / Tensions; My documents: both, and the full queue is read while the request scope is mine", async () => {
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    const mine = await screen.findByRole("radio", { name: "My documents" });
    expect(screen.getByRole("link", { name: "My documents" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Review" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Tensions" })).toBeNull();
    act(() => {
      fireEvent.click(mine);
    });
    expect(getRequestScope()).toBe("mine");
    const review = await screen.findByRole("link", { name: "Review" });
    expect(screen.getByRole("link", { name: "Tensions" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Admin" })).toBeNull();
    act(() => {
      fireEvent.click(review);
    });
    // The owner's full queue (not the page-diff-only reviewer view), marked as his own store's.
    expect(await screen.findByRole("heading", { name: "Review queue" })).toBeTruthy();
    expect(screen.getByTestId("scope-note").textContent).toMatch(/only your own store/);
    await waitFor(() =>
      expect(apiMock.mock.calls.some(([p]) => String(p).startsWith("/admin/review?"))).toBe(true),
    );
    expect(getRequestScope()).toBe("mine");
  });
});

describe("the entity split (R-141b-18)", () => {
  it("is absent in the team corpus and reads nothing there", () => {
    render(
      <StaticScopeProvider scope="corpus">
        <EntitySplit entityId="e-1" />
      </StaticScopeProvider>,
    );
    expect(screen.queryByTestId("entity-split")).toBeNull();
    expect(store.listEntityMerges).not.toHaveBeenCalled();
  });

  it("in scope mine lists the merges in force and splits one with a note", async () => {
    store.listEntityMerges.mockResolvedValue([
      { audit_id: 41, winner_id: "e-1", loser_id: "e-2", merged_at: "2026-11-12T09:00:00Z" },
    ]);
    vi.mocked(getEntity).mockResolvedValue({ canonical_name: "Синтетический насос" } as never);
    store.splitEntity.mockResolvedValue({ split: true, winner_id: "e-1", loser_id: "e-2" });
    const onSplit = vi.fn();
    render(
      <StaticScopeProvider scope="mine">
        <EntitySplit entityId="e-1" onSplit={onSplit} />
      </StaticScopeProvider>,
    );
    const panel = await screen.findByTestId("entity-split");
    expect(await within(panel).findByText("Синтетический насос")).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: "Split" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Split" }));
    expect(within(dialog).getByText(/A note is required/)).toBeTruthy();
    expect(store.splitEntity).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByLabelText("Note"), { target: { value: "two pumps" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Split" }));
    });
    expect(store.splitEntity).toHaveBeenCalledWith("e-1", 41, "two pumps");
    expect(onSplit).toHaveBeenCalled();
    expect(await screen.findByText(/is a separate entity again/)).toBeTruthy();
  });

  it("a merge already split (409) says so in words", async () => {
    store.listEntityMerges.mockResolvedValue([
      { audit_id: 7, winner_id: "e-1", loser_id: "e-3", merged_at: "2026-11-12T09:00:00Z" },
    ]);
    vi.mocked(getEntity).mockRejectedValue(new ApiError(404, "unknown"));
    store.splitEntity.mockRejectedValue(new ApiError(409, "that merge is no longer in force"));
    render(
      <StaticScopeProvider scope="mine">
        <EntitySplit entityId="e-1" />
      </StaticScopeProvider>,
    );
    const panel = await screen.findByTestId("entity-split");
    expect(await within(panel).findByText("e-3")).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: "Split" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Note"), { target: { value: "n" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Split" }));
    });
    expect(within(dialog).getByText(/no longer in force/)).toBeTruthy();
  });
});

describe("the header the split requests carry", () => {
  it("is mine under the static provider", () => {
    render(
      <StaticScopeProvider scope="mine">
        <span />
      </StaticScopeProvider>,
    );
    expect(getRequestScope()).toBe("mine");
    expect(SCOPE_HEADER).toBe("X-KM-Scope");
  });
});
