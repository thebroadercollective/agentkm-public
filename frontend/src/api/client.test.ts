import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, api, login, navigation } from "./client";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("api", () => {
  it("sends credentials and parses JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    const out = await api<{ ok: boolean }>("/auth/me");
    expect(out).toEqual({ ok: true });
    expect(fetchMock).toHaveBeenCalledWith(
      "/auth/me",
      expect.objectContaining({ credentials: "include" }),
    );
  });

  it("redirects to /login on 401", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "no" }, 401)));
    const nav = vi.spyOn(navigation, "toLogin").mockImplementation(() => {});
    await expect(api("/traces/abc")).rejects.toBeInstanceOf(ApiError);
    expect(nav).toHaveBeenCalledOnce();
  });

  it("throws ApiError with status on non-OK without redirecting", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "x" }, 403)));
    const nav = vi.spyOn(navigation, "toLogin").mockImplementation(() => {});
    const err = await api("/admin/jobs").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(403);
    expect(nav).not.toHaveBeenCalled();
  });
});

describe("login", () => {
  it("does NOT redirect on 401 (bad credentials surface to the form)", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({ detail: "bad" }, 401)));
    const nav = vi.spyOn(navigation, "toLogin").mockImplementation(() => {});
    const err = await login("alice", "wrong").catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(401);
    expect(nav).not.toHaveBeenCalled();
  });

  it("POSTs username/password as JSON", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ ok: true }));
    vi.stubGlobal("fetch", fetchMock);
    await login("alice", "pw");
    expect(fetchMock).toHaveBeenCalledWith(
      "/auth/login",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ username: "alice", password: "pw" }),
      }),
    );
  });
});
