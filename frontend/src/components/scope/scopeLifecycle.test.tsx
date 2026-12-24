// PUS (session 142 lane E-UI), the scope's lifecycle against the real client: a reload with a remembered `mine`
// reads its view once, in scope mine (never first in the corpus with no header); a switch drops the Ask page's
// per-tab restore pointers; a purge-pending store's fixed 403 on GET /me/store does not loop.
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "../../App";
import {
  DETAIL_SWITCHED_OFF,
  SCOPE_HEADER,
  isScopedApiUrl,
  setRequestScope,
} from "../../api/scope";
import { storeView } from "../../api/storeFixtures";
import { LAST_CONVERSATION_KEY, LAST_TRACE_KEY } from "../../views/ask/storage";
import { ScopeProvider, useScope } from "./ScopeContext";

const USER = { user_id: "u-1", display: "Synthetic", role: "user", can_adjudicate: false };

function json(body: unknown, status = 200): Promise<Response> {
  return Promise.resolve(
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }),
  );
}

function scopeOf(init: RequestInit | undefined): string {
  const h = (init?.headers ?? {}) as Record<string, string>;
  return h[SCOPE_HEADER] ?? "corpus";
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  setRequestScope("corpus");
  window.sessionStorage.clear();
});

describe("a reload in scope mine", () => {
  it("holds the view until the store read, so every scoped read carries the header", async () => {
    window.sessionStorage.setItem("km-scope", "mine");
    const calls: { path: string; scope: string }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string, init?: RequestInit) => {
        calls.push({ path, scope: scopeOf(init) });
        if (path === "/auth/me") return json(USER);
        if (path.startsWith("/me/store")) return json(storeView());
        if (path === "/ask/languages")
          return json({ default: "auto", languages: [], conversations: true });
        if (path.startsWith("/conversations/")) return json({ detail: "not found" }, 404);
        return json([]);
      }),
    );
    render(
      <MemoryRouter initialEntries={["/ask/c/conv-9"]}>
        <App />
      </MemoryRouter>,
    );
    await waitFor(() =>
      expect(calls.some((c) => c.path.startsWith("/conversations/conv-9"))).toBe(true),
    );
    const scoped = calls.filter((c) => isScopedApiUrl(c.path) && c.path !== "/ask/languages");
    expect(scoped.length).toBeGreaterThan(0);
    expect(scoped.filter((c) => c.scope !== "mine")).toEqual([]);
  });
});

function Switcher() {
  const { setScope, scope } = useScope();
  return (
    <button type="button" onClick={() => setScope(scope === "mine" ? "corpus" : "mine")}>
      switch
    </button>
  );
}

describe("a switch", () => {
  it("drops the Ask page's restore pointers of the scope it leaves", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(() => json(storeView())),
    );
    window.sessionStorage.setItem(LAST_TRACE_KEY, "t-corpus");
    window.sessionStorage.setItem(LAST_CONVERSATION_KEY, "c-corpus");
    render(
      <ScopeProvider userId="u-1">
        <Switcher />
      </ScopeProvider>,
    );
    await act(async () => {});
    act(() => screen.getByRole("button", { name: "switch" }).click());
    expect(window.sessionStorage.getItem(LAST_TRACE_KEY)).toBeNull();
    expect(window.sessionStorage.getItem(LAST_CONVERSATION_KEY)).toBeNull();
  });
});

describe("a purge-pending store", () => {
  it("GET /me/store's fixed 403 is shown once and is not re-read in a loop", async () => {
    const f = vi.fn(() => json({ detail: DETAIL_SWITCHED_OFF }, 403));
    vi.stubGlobal("fetch", f);
    function Refusal() {
      return <p data-testid="refusal">{useScope().refusal ?? ""}</p>;
    }
    render(
      <ScopeProvider userId="u-1">
        <Refusal />
      </ScopeProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("refusal").textContent).toMatch(/switched off/));
    await act(async () => {
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(f).toHaveBeenCalledTimes(1);
  });
});
