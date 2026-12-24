// Lane E2E: a rail PATCH (rename / star / archive) announces the updated conversation, so the open conversation
// page can follow it (the live e2e found the header keeping the old title after a rail rename).
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Conversation } from "../../api/types";

vi.mock("../../api/endpoints", () => ({
  listConversations: vi.fn(async () => []),
  patchConversation: vi.fn(),
}));

import * as endpoints from "../../api/endpoints";
import { CONVERSATION_PATCHED_EVENT, useConversations } from "./useConversations";
import { THREADS_CHANGED_EVENT } from "./useThreads";

const ep = vi.mocked(endpoints);

const CONV: Conversation = {
  conversation_id: "c-1",
  title: "Renamed",
  answer_language: null,
  starred: true,
  archived: false,
  created_at: "2026-11-08T00:00:00Z",
  updated_at: "2026-11-08T00:01:00Z",
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function listen() {
  const seen: { patched: unknown[]; threads: number } = { patched: [], threads: 0 };
  const onPatched = (e: Event) => seen.patched.push((e as CustomEvent).detail);
  const onThreads = () => (seen.threads += 1);
  window.addEventListener(CONVERSATION_PATCHED_EVENT, onPatched);
  window.addEventListener(THREADS_CHANGED_EVENT, onThreads);
  return {
    seen,
    stop: () => {
      window.removeEventListener(CONVERSATION_PATCHED_EVENT, onPatched);
      window.removeEventListener(THREADS_CHANGED_EVENT, onThreads);
    },
  };
}

describe("useConversations.update", () => {
  it("announces the PATCHed conversation (its server body) and refreshes the lists", async () => {
    ep.patchConversation.mockResolvedValue(CONV);
    const l = listen();
    const { result } = renderHook(() => useConversations(true, "all"));
    let ok = false;
    await act(async () => {
      ok = await result.current.update("c-1", { title: "Renamed" });
    });
    l.stop();
    expect(ok).toBe(true);
    expect(ep.patchConversation).toHaveBeenCalledWith("c-1", { title: "Renamed" });
    expect(l.seen.patched).toEqual([CONV]);
    expect(l.seen.threads).toBe(1);
  });

  it("a failed PATCH announces nothing and returns false", async () => {
    ep.patchConversation.mockRejectedValue(new Error("422"));
    const l = listen();
    const { result } = renderHook(() => useConversations(true, "all"));
    let ok = true;
    await act(async () => {
      ok = await result.current.update("c-1", { starred: true });
    });
    l.stop();
    expect(ok).toBe(false);
    expect(l.seen.patched).toEqual([]);
    expect(l.seen.threads).toBe(0);
  });
});
