// PUS-T5.1 (session 142 lane E-UI): every scripted request carries the scope header in scope `mine`, none in scope
// `corpus`; a scope refusal (the two fixed 403 bodies) reaches the listener; multipart bodies keep their own type.
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api } from "./client";
import {
  DETAIL_NOT_ENABLED,
  DETAIL_SWITCHED_OFF,
  SCOPE_HEADER,
  isHeaderlessScopedFetch,
  isScopedApiUrl,
  onScopeRefusal,
  personalSafeImageUrl,
  setRequestScope,
} from "./scope";
import { askStream } from "./sse";

afterEach(() => {
  setRequestScope("corpus");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function headerOf(init: RequestInit | undefined, name: string): string | undefined {
  const h = (init?.headers ?? {}) as Record<string, string>;
  const key = Object.keys(h).find((k) => k.toLowerCase() === name.toLowerCase());
  return key === undefined ? undefined : h[key];
}

describe("the scope header on api()", () => {
  it("is absent in scope corpus (absent = corpus)", async () => {
    const f = vi.fn().mockResolvedValue(json({}));
    vi.stubGlobal("fetch", f);
    await api("/conversations");
    expect(headerOf(f.mock.calls[0][1] as RequestInit, SCOPE_HEADER)).toBeUndefined();
  });

  it("is `mine` on every request in scope mine", async () => {
    const f = vi.fn().mockImplementation(() => Promise.resolve(json({})));
    vi.stubGlobal("fetch", f);
    setRequestScope("mine");
    for (const p of [
      "/conversations",
      "/entities?q=x",
      "/admin/review",
      "/chunks/c/view",
      "/saved",
    ]) {
      await api(p);
    }
    expect(f).toHaveBeenCalledTimes(5);
    for (const call of f.mock.calls) {
      expect(headerOf(call[1] as RequestInit, SCOPE_HEADER)).toBe("mine");
    }
  });

  it("rides the /ask stream too (sse.ts has its own fetch)", async () => {
    setRequestScope("mine");
    const f = vi.fn().mockResolvedValue(
      new Response("event: final\ndata: {}\n\n", {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );
    await askStream("q", {}, f as unknown as typeof fetch);
    expect(headerOf(f.mock.calls[0][1] as RequestInit, SCOPE_HEADER)).toBe("mine");
    expect(headerOf(f.mock.calls[0][1] as RequestInit, "Content-Type")).toBe("application/json");
  });

  it("a FormData body keeps the browser's multipart type (no forced JSON content type)", async () => {
    const f = vi.fn().mockResolvedValue(json({ received: [], received_bytes: 0 }));
    vi.stubGlobal("fetch", f);
    const fd = new FormData();
    fd.append("0", new Blob(["x"]), "a.txt");
    await api("/me/store/upload-session/s/files", { method: "POST", body: fd });
    expect(headerOf(f.mock.calls[0][1] as RequestInit, "Content-Type")).toBeUndefined();
  });
});

describe("scope refusals", () => {
  it.each([DETAIL_SWITCHED_OFF, DETAIL_NOT_ENABLED])(
    "403 %s reaches the listener",
    async (detail) => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail }, 403)));
      const seen: string[] = [];
      const off = onScopeRefusal((d) => seen.push(d));
      const err = await api("/conversations").catch((e: unknown) => e);
      off();
      expect(err).toBeInstanceOf(ApiError);
      expect(seen).toEqual([detail]);
    },
  );

  it("the /ask stream's 403 switched-off body reaches the listener and the user reads the message", async () => {
    setRequestScope("mine");
    const f = vi.fn().mockResolvedValue(json({ detail: DETAIL_SWITCHED_OFF }, 403));
    const seen: string[] = [];
    const off = onScopeRefusal((d) => seen.push(d));
    const errors: string[] = [];
    await askStream("q", { onError: (e) => errors.push(e.detail) }, f as unknown as typeof fetch);
    off();
    expect(seen).toEqual([DETAIL_SWITCHED_OFF]);
    expect(errors[0]).toMatch(/switched off/);
    expect(errors[0]).not.toMatch(/HTTP 403/);
  });

  it("another 403 is not a scope refusal", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(json({ detail: "admin role required" }, 403)));
    const seen: string[] = [];
    const off = onScopeRefusal((d) => seen.push(d));
    await api("/admin/users").catch(() => undefined);
    off();
    expect(seen).toEqual([]);
  });
});

describe("URLs the browser fetches without script", () => {
  it("names the scoped routes and not the always-personal or corpus-only image routes", () => {
    expect(isScopedApiUrl("/chunks/abc/view")).toBe(true);
    expect(isScopedApiUrl("/conversations/x/export.md")).toBe(true);
    expect(isScopedApiUrl("/pages/p1")).toBe(true);
    expect(isScopedApiUrl("/probe")).toBe(true); // km.api.probe reads the scope (review NIT-3)
    expect(isScopedApiUrl("/probes")).toBe(false);
    expect(isScopedApiUrl("/chunks?x=1")).toBe(true);
    expect(isScopedApiUrl("/me/store/pages/" + "a".repeat(64) + "/0.png")).toBe(false);
    expect(isScopedApiUrl("/derived/pages/" + "a".repeat(64) + "/0.png")).toBe(false);
  });

  it("a link to an app route is a navigation; an image source or a download href is a header-less read", () => {
    expect(isHeaderlessScopedFetch("href", "/ask/c/123")).toBe(false);
    expect(isHeaderlessScopedFetch("href", "/pages/p1")).toBe(false);
    expect(isHeaderlessScopedFetch("href", "/entities/e1")).toBe(false);
    expect(isHeaderlessScopedFetch("href", "/entities/e1/view")).toBe(true);
    expect(isHeaderlessScopedFetch("href", "/conversations/x/export.md")).toBe(true);
    expect(isHeaderlessScopedFetch("src", "/pages/p1")).toBe(true);
    expect(isHeaderlessScopedFetch("src", "/chunks/c/view")).toBe(true);
    expect(isHeaderlessScopedFetch("src", "/me/store/pages/" + "c".repeat(64) + "/1.png")).toBe(
      false,
    );
  });

  it("in scope mine a page image comes only from /me/store/pages/", () => {
    const sha = "b".repeat(64);
    expect(personalSafeImageUrl(`/me/store/pages/${sha}/2.png`, "mine")).toBe(
      `/me/store/pages/${sha}/2.png`,
    );
    expect(personalSafeImageUrl(`/derived/pages/${sha}/2.png`, "mine")).toBeNull();
    expect(personalSafeImageUrl(`/derived/pages/${sha}/2.png`, "corpus")).toBe(
      `/derived/pages/${sha}/2.png`,
    );
    expect(personalSafeImageUrl(null, "mine")).toBeNull();
  });
});
