import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn(), logout: vi.fn() };
});
import { api, logout } from "../../api/client";
import type { UserCtx } from "../../api/types";
import { AppShell } from "./AppShell";
import { StaticScopeProvider } from "../scope/ScopeContext";
import { storeView } from "../../api/storeFixtures";
import { setRequestScope } from "../../api/scope";

const apiMock = vi.mocked(api);
const logoutMock = vi.mocked(logout);

const USER: UserCtx = {
  user_id: "u",
  display: "Dana Petrova",
  role: "user",
  can_adjudicate: false,
};

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderShell(user: UserCtx | null = USER, path = "/ask") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path="*"
          element={
            <AppShell user={user} isReviewer={false} isAdmin={false}>
              <p>page body</p>
            </AppShell>
          }
        />
        <Route path="/login" element={<p>login page</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("AppShell rail", () => {
  it("renders the brand, primary links, the page body and the footer", async () => {
    apiMock.mockResolvedValue([]);
    renderShell();
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "AgentKM" })).toBeTruthy();
    for (const name of ["Ask", "Inspector", "Browse"]) {
      expect(within(nav).getByRole("link", { name })).toBeTruthy();
    }
    expect(screen.getByText("page body")).toBeTruthy();
    expect(screen.getByText("Dana Petrova")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Theme: System/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
    await waitFor(() => expect(apiMock).toHaveBeenCalled());
  });

  it("marks the current section with aria-current", () => {
    apiMock.mockResolvedValue([]);
    renderShell(USER, "/browse");
    expect(screen.getByRole("link", { name: "Browse" }).getAttribute("aria-current")).toBe("page");
    expect(screen.getByRole("link", { name: "Ask" }).getAttribute("aria-current")).toBeNull();
  });

  it("lists Recent and Saved threads that open /ask/:traceId", async () => {
    apiMock.mockImplementation((path: string) =>
      Promise.resolve(
        path === "/saved"
          ? [{ trace_id: "s-1", name: "Pump rating" }]
          : [{ trace_id: "r-1", query: "What does the manual say about seals?" }],
      ),
    );
    renderShell();
    const recent = await screen.findByRole("link", {
      name: "What does the manual say about seals?",
    });
    expect(recent.getAttribute("href")).toBe("/ask/r-1");
    expect(screen.getByRole("link", { name: "Pump rating" }).getAttribute("href")).toBe("/ask/s-1");
  });

  it("shows empty thread lists without an error while the endpoints are missing", async () => {
    apiMock.mockRejectedValue(new Error("404"));
    renderShell();
    await waitFor(() => expect(apiMock).toHaveBeenCalledTimes(2));
    expect(screen.getByText("Saved answers appear here.")).toBeTruthy();
    expect(screen.getByText("Your questions appear here.")).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("collapses a thread list and remembers it", () => {
    apiMock.mockResolvedValue([]);
    renderShell();
    const toggle = screen.getByRole("button", { name: "Recent" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("Your questions appear here.")).toBeNull();
    expect(JSON.parse(window.localStorage.getItem("km-rail-lists") ?? "{}")).toEqual({
      saved: true,
      recent: false,
    });
  });

  it("collapses to an icon rail: links keep their accessible names, lists are hidden", () => {
    apiMock.mockResolvedValue([]);
    renderShell();
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(screen.getByRole("button", { name: "Expand sidebar" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Inspector" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Recent" })).toBeNull();
    expect(window.localStorage.getItem("km-rail")).toBe("collapsed");
  });

  it("signs out through the logout API and goes to /login", async () => {
    apiMock.mockResolvedValue([]);
    logoutMock.mockResolvedValue({});
    renderShell();
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByText("login page")).toBeTruthy();
    expect(logoutMock).toHaveBeenCalledTimes(1);
  });

  it("offers Sign in (no thread lists, no fetch) when signed out", () => {
    renderShell(null);
    expect(screen.getByRole("link", { name: "Sign in" }).getAttribute("href")).toBe("/login");
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Recent" })).toBeNull();
    expect(apiMock).not.toHaveBeenCalled();
  });
});

// Session 138 lane L-FIX (frontend review m3): the mobile drawer moves focus in, traps Tab, returns focus.
describe("AppShell mobile drawer focus", () => {
  beforeEach(() => {
    apiMock.mockResolvedValue([]);
    vi.stubGlobal(
      "matchMedia",
      vi.fn().mockImplementation((q: string) => ({
        matches: true,
        media: q,
        addEventListener: () => {},
        removeEventListener: () => {},
      })),
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("focuses into the drawer, keeps Tab inside it and returns focus to the opener", async () => {
    renderShell();
    const opener = screen.getByRole("button", { name: "Open navigation" });
    opener.focus();
    fireEvent.click(opener);
    const nav = screen.getByRole("navigation", { name: "Main" });
    await waitFor(() => expect(nav.contains(document.activeElement)).toBe(true));
    const focusables = Array.from(
      nav.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    );
    const last = focusables[focusables.length - 1];
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    expect(document.activeElement).toBe(focusables[0]);
    fireEvent.keyDown(focusables[0], { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(last);
    fireEvent.click(screen.getByRole("button", { name: "Close navigation" }));
    await waitFor(() => expect(document.activeElement).toBe(opener));
  });
});

describe("the scope on a collapsed rail (review MINOR-3)", () => {
  function shellIn(scope: "corpus" | "mine") {
    return render(
      <MemoryRouter initialEntries={["/ask"]}>
        <StaticScopeProvider scope={scope} store={storeView()}>
          <AppShell user={USER} isReviewer={false} isAdmin={false}>
            <p>page body</p>
          </AppShell>
        </StaticScopeProvider>
      </MemoryRouter>,
    );
  }
  afterEach(() => setRequestScope("corpus"));

  it("in scope mine a collapsed rail still names the scope", () => {
    apiMock.mockResolvedValue([]);
    shellIn("mine");
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(screen.queryByRole("radiogroup", { name: "Ask and browse" })).toBeNull();
    const badge = screen.getByTestId("scope-badge");
    expect(badge.getAttribute("aria-label")).toMatch(/My documents/);
  });

  it("control: no badge in the team corpus, and none on an expanded rail (the selector shows the scope)", () => {
    apiMock.mockResolvedValue([]);
    shellIn("corpus");
    fireEvent.click(screen.getByRole("button", { name: "Collapse sidebar" }));
    expect(screen.queryByTestId("scope-badge")).toBeNull();
    cleanup();
    window.localStorage.clear(); // the rail's collapsed state is remembered; start expanded
    shellIn("mine");
    expect(screen.queryByTestId("scope-badge")).toBeNull();
    expect(screen.getByRole("radiogroup", { name: "Ask and browse" })).toBeTruthy();
  });
});
