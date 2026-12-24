// PUS-T5.1 / PUS-P5-X4 (session 142 lane E-UI): the selector is shown only for an enabled store; a switch puts the
// header on the next request and leaves a one-scope view; a scope refusal shows its message and falls back to corpus.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  DETAIL_SWITCHED_OFF,
  getRequestScope,
  reportScopeRefusal,
  scopeHeaders,
  setRequestScope,
} from "../../api/scope";
import { storeView } from "../../api/storeFixtures";
import { ScopeProvider, useScope } from "./ScopeContext";
import { ScopeSelector } from "./ScopeSelector";

vi.mock("../../api/store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/store")>();
  return { ...actual, getMyStore: vi.fn() };
});
import { getMyStore } from "../../api/store";

const storeMock = vi.mocked(getMyStore);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  setRequestScope("corpus");
  try {
    window.sessionStorage.clear();
  } catch {
    /* ignore */
  }
});

function Where() {
  const { pathname } = useLocation();
  const { scope, refusal } = useScope();
  return (
    <p data-testid="where">
      {pathname}|{scope}|{refusal ?? ""}
    </p>
  );
}

function harness(path = "/ask") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <ScopeProvider userId="u-1">
        <ScopeSelector />
        <Routes>
          <Route path="*" element={<Where />} />
        </Routes>
      </ScopeProvider>
    </MemoryRouter>,
  );
}

describe("the scope selector", () => {
  it("is absent when the store is not enabled (no store, or frozen)", async () => {
    for (const s of [storeView({ enabled: false }), storeView({ enabled: false, frozen: true })]) {
      storeMock.mockResolvedValueOnce(s);
      harness();
      await waitFor(() => expect(storeMock).toHaveBeenCalled());
      await act(async () => {});
      expect(screen.queryByRole("radiogroup", { name: "Ask and browse" })).toBeNull();
      cleanup();
      storeMock.mockClear();
    }
  });

  it("is absent when the store read fails", async () => {
    storeMock.mockRejectedValueOnce(new Error("HTTP 404"));
    harness();
    await waitFor(() => expect(storeMock).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });

  it("offers Team corpus | My documents for an enabled store, and a switch sets the request header", async () => {
    storeMock.mockResolvedValueOnce(storeView());
    harness();
    const mine = await screen.findByRole("radio", { name: "My documents" });
    expect(screen.getByRole("radio", { name: "Team corpus" }).getAttribute("aria-checked")).toBe(
      "true",
    );
    expect(scopeHeaders()).toEqual({});
    fireEvent.click(mine);
    expect(getRequestScope()).toBe("mine");
    expect(scopeHeaders()).toEqual({ "X-KM-Scope": "mine" });
    fireEvent.click(screen.getByRole("radio", { name: "Team corpus" }));
    expect(scopeHeaders()).toEqual({});
  });

  it("a switch leaves an open conversation (its scope was fixed when it was created)", async () => {
    storeMock.mockResolvedValueOnce(storeView());
    harness("/ask/c/conv-1");
    fireEvent.click(await screen.findByRole("radio", { name: "My documents" }));
    expect(screen.getByTestId("where").textContent).toBe("/ask|mine|");
  });

  it("a switch on the Ask start page or Browse stays on the page", async () => {
    storeMock.mockResolvedValueOnce(storeView());
    harness("/browse");
    fireEvent.click(await screen.findByRole("radio", { name: "My documents" }));
    expect(screen.getByTestId("where").textContent).toBe("/browse|mine|");
  });

  it("a remembered `mine` is applied only once the store reads enabled", async () => {
    window.sessionStorage.setItem("km-scope", "mine");
    storeMock.mockResolvedValueOnce(storeView({ enabled: false, frozen: true }));
    harness();
    await waitFor(() => expect(storeMock).toHaveBeenCalled());
    await act(async () => {});
    expect(getRequestScope()).toBe("corpus");
  });
});

describe("a scope refusal (PUS-P5-X4)", () => {
  it("shows the switched-off message, not a generic error, and falls back to the team corpus", async () => {
    storeMock.mockResolvedValue(storeView());
    harness();
    fireEvent.click(await screen.findByRole("radio", { name: "My documents" }));
    expect(getRequestScope()).toBe("mine");
    act(() => reportScopeRefusal(DETAIL_SWITCHED_OFF));
    const where = screen.getByTestId("where").textContent ?? "";
    expect(where).toMatch(/\|corpus\|Your personal store is switched off/);
    expect(where).not.toMatch(/403/);
    expect(getRequestScope()).toBe("corpus");
    await waitFor(() => expect(storeMock).toHaveBeenCalledTimes(2));
  });
});

describe("sign-out and a user change (review MINOR-4)", () => {
  function Ready() {
    const { scope, ready } = useScope();
    return (
      <p data-testid="ready">
        {scope}|{ready ? "ready" : "held"}
      </p>
    );
  }
  function tree(userId: string | null) {
    return (
      <MemoryRouter initialEntries={["/ask"]}>
        <ScopeProvider userId={userId}>
          <ScopeSelector />
          <Ready />
        </ScopeProvider>
      </MemoryRouter>
    );
  }

  it("a sign-out forgets the remembered `mine`: the next user of the tab starts in the team corpus", async () => {
    storeMock.mockResolvedValue(storeView());
    const r = render(tree("u-1"));
    fireEvent.click(await screen.findByRole("radio", { name: "My documents" }));
    expect(window.sessionStorage.getItem("km-scope")).toBe("mine");
    r.rerender(tree(null));
    await act(async () => {});
    expect(getRequestScope()).toBe("corpus");
    expect(window.sessionStorage.getItem("km-scope")).not.toBe("mine");
    r.rerender(tree("u-2"));
    await screen.findByRole("radio", { name: "My documents" });
    expect(getRequestScope()).toBe("corpus");
    expect(screen.getByTestId("ready").textContent).toBe("corpus|ready");
  });

  it("a user change holds the routed view until the new user's store is read", async () => {
    window.sessionStorage.setItem("km-scope", "mine");
    let release: (v: ReturnType<typeof storeView>) => void = () => {};
    storeMock.mockResolvedValueOnce(storeView());
    const r = render(tree("u-1"));
    await waitFor(() => expect(screen.getByTestId("ready").textContent).toBe("mine|ready"));
    storeMock.mockImplementationOnce(() => new Promise((ok) => (release = ok as typeof release)));
    r.rerender(tree("u-2"));
    expect(screen.getByTestId("ready").textContent).toMatch(/\|held$/);
    await act(async () => release(storeView()));
    await waitFor(() => expect(screen.getByTestId("ready").textContent).toBe("mine|ready"));
  });
});
