import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "./App";
import { ApiError } from "./api/client";
import type { UserCtx } from "./api/types";

vi.mock("./api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api/client")>();
  return { ...actual, api: vi.fn(), searchDocuments: vi.fn() };
});
import { api } from "./api/client";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function user(role: "user" | "admin", canAdjudicate = false): UserCtx {
  return { user_id: "u", display: "U", role, can_adjudicate: canAdjudicate };
}

describe("App nav role gating", () => {
  it("shows the Admin link for admins", async () => {
    apiMock.mockResolvedValue(user("admin"));
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: "Admin" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Inspector" })).toBeTruthy();
  });

  it("hides the Admin link for non-admin users", async () => {
    apiMock.mockResolvedValue(user("user"));
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    await waitFor(() => expect(apiMock).toHaveBeenCalledWith("/auth/me", { redirectOn401: false }));
    expect(screen.getByRole("link", { name: "Inspector" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Admin" })).toBeNull();
  });

  it("hides the Admin link when unauthenticated (401 from /auth/me)", async () => {
    apiMock.mockRejectedValue(new ApiError(401, "unauthenticated"));
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    await waitFor(() => expect(apiMock).toHaveBeenCalled());
    expect(screen.queryByRole("link", { name: "Admin" })).toBeNull();
    expect(screen.getByRole("link", { name: "Ask" })).toBeTruthy();
  });

  it("always shows the Browse link ([user] guard — any authenticated user)", async () => {
    apiMock.mockResolvedValue(user("user"));
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: "Browse" })).toBeTruthy();
  });

  it("shows Browse even before the session probe resolves (unauthenticated too)", async () => {
    apiMock.mockRejectedValue(new ApiError(401, "unauthenticated"));
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: "Browse" })).toBeTruthy();
  });

  it("shows Tensions AND Review (both reviewer-gated) but NOT Admin for a plain reviewer (can_adjudicate, not admin)", async () => {
    // M9 amendment (D-IMPL-66): page_diff review is now reviewer-grantable, so
    // Review is reviewer-gated like Tensions — a non-admin can_adjudicate
    // reviewer sees BOTH nav links (Review.tsx scopes them to the page_diff-
    // only view internally). Admin (user management, thresholds, etc.) stays
    // admin-only.
    apiMock.mockResolvedValue(user("user", true));
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: "Tensions" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "Review" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Admin" })).toBeNull();
  });

  it("hides Tensions + Review for a plain user (not admin, not can_adjudicate)", async () => {
    apiMock.mockResolvedValue(user("user", false));
    render(
      <MemoryRouter initialEntries={["/ask"]}>
        <App />
      </MemoryRouter>,
    );
    await waitFor(() => expect(apiMock).toHaveBeenCalled());
    expect(screen.queryByRole("link", { name: "Tensions" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Review" })).toBeNull();
  });
});

describe("Browse / Pages routing (Wave 6a A3 pinned decision: three top-level routes)", () => {
  // A3 filled in the Browse/PageView/RevisionDiff views (previously stubs), so these
  // routing tests now assert on a stable element of the REAL view rather than removed
  // "coming soon." stub text. A topic page (entity_id: null) keeps the fixture minimal —
  // it skips the entity/tensions/graph fetches (see PageView.test.tsx) so this describe
  // block only needs to path-route `/auth/me`, `/entities` (Browse search) and
  // `/pages/:id`(`/revisions`).
  const ROUTE_PAGE = {
    page_id: "e-1",
    kind: "topic",
    entity_id: null,
    topic_slug: "route-test",
    title: "Route Test Topic",
    current_rev: 1,
    markdown: "# Route Test Topic\n\nBody text.",
    generator_version: "synth-v1",
  };

  const ROUTE_REVS = [
    {
      rev: 1,
      claim_set_hash: "h1",
      generator_version: "synth-v1",
      diff_flagged: false,
      is_current: true,
      created_at: null,
    },
  ];

  function routeApi(role: "user" | "admin", canAdjudicate = false) {
    return (path: string) => {
      if (path === "/auth/me") return Promise.resolve(user(role, canAdjudicate));
      if (path.startsWith("/entities")) return Promise.resolve([]); // Browse search
      if (path.endsWith("/revisions")) return Promise.resolve(ROUTE_REVS);
      if (path.includes("/pages/")) return Promise.resolve(ROUTE_PAGE);
      return Promise.resolve(user(role, canAdjudicate));
    };
  }

  it("resolves /browse to the Browse view", async () => {
    apiMock.mockImplementation(routeApi("user"));
    render(
      <MemoryRouter initialEntries={["/browse"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Browse" })).toBeTruthy();
  });

  it("resolves /pages/:id to the page-view route", async () => {
    apiMock.mockImplementation(routeApi("user"));
    render(
      <MemoryRouter initialEntries={["/pages/e-1"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Route Test Topic" })).toBeTruthy();
  });

  it("resolves /entities/:id to the plain view of an entity", async () => {
    apiMock.mockImplementation(routeApi("user"));
    render(
      <MemoryRouter initialEntries={["/entities/e-1"]}>
        <App />
      </MemoryRouter>,
    );
    // its read is not mocked here (no server behind a relative URL): the view itself says so
    expect(await screen.findByText("Could not load this entity")).toBeTruthy();
  });

  it("resolves /pages/:id/diff to the revision-diff route", async () => {
    apiMock.mockImplementation(routeApi("user"));
    render(
      <MemoryRouter initialEntries={["/pages/e-1/diff"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Revision diff" })).toBeTruthy();
  });

  it("Browse/Pages routes are visible to any authenticated user (no reviewer/admin gate)", async () => {
    apiMock.mockImplementation(routeApi("user", false));
    render(
      <MemoryRouter initialEntries={["/pages/e-1"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Route Test Topic" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Review" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Admin" })).toBeNull();
  });
});

describe("App shell routes (session 138 L-S: pre-declared table, rail outside /login)", () => {
  it("renders /login without the rail", async () => {
    apiMock.mockRejectedValue(new ApiError(401, "unauthenticated"));
    render(
      <MemoryRouter initialEntries={["/login"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "AgentKM" })).toBeTruthy();
    expect(screen.getByLabelText("Username")).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Main" })).toBeNull();
  });

  it("resolves /ask/:traceId to the Ask view inside the shell", async () => {
    apiMock.mockResolvedValue(user("user"));
    render(
      <MemoryRouter initialEntries={["/ask/trace-123"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("textbox", { name: "Ask the corpus" })).toBeTruthy();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeTruthy();
  });

  it("resolves /saved to the saved-answers page", async () => {
    apiMock.mockResolvedValue(user("user"));
    render(
      <MemoryRouter initialEntries={["/saved"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Saved answers" })).toBeTruthy();
  });

  it("redirects unknown paths to /ask inside the shell", async () => {
    apiMock.mockResolvedValue(user("user"));
    render(
      <MemoryRouter initialEntries={["/no-such-page"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("textbox", { name: "Ask the corpus" })).toBeTruthy();
  });
});
