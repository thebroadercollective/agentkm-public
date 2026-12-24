import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn() };
});
import { ApiError, api } from "../../api/client";
import { notifyThreadsChanged, parseRecent, parseSaved, useThreads } from "./useThreads";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("parseRecent / parseSaved", () => {
  it("maps the B2 rows to threads", () => {
    expect(
      parseRecent([
        { trace_id: "t1", ts: "2026-11-01T10:00:00Z", query: "What is the rated pressure?" },
      ]),
    ).toEqual([
      { traceId: "t1", title: "What is the rated pressure?", ts: "2026-11-01T10:00:00Z" },
    ]);
  });

  it("maps the B3 rows (name wins over query) and accepts an {items} envelope", () => {
    expect(
      parseSaved({ items: [{ trace_id: "t2", name: "Pump rating", created_at: "2026-11-02" }] }),
    ).toEqual([{ traceId: "t2", title: "Pump rating", ts: "2026-11-02" }]);
  });

  it("drops rows without a trace id and tolerates any non-list payload", () => {
    expect(parseRecent([{ query: "no id" }, null, 3])).toEqual([]);
    expect(parseRecent({ detail: "Not Found" })).toEqual([]);
    expect(parseSaved(undefined)).toEqual([]);
  });
});

describe("useThreads", () => {
  it("loads both lists for a signed-in user", async () => {
    apiMock.mockImplementation((path: string) =>
      Promise.resolve(
        path === "/saved"
          ? [{ trace_id: "s1", name: "Saved one" }]
          : [{ trace_id: "r1", query: "Recent one" }],
      ),
    );
    const { result } = renderHook(() => useThreads(true));
    await waitFor(() => expect(result.current.recent).toHaveLength(1));
    expect(result.current.saved[0].title).toBe("Saved one");
    expect(apiMock).toHaveBeenCalledWith("/saved", { redirectOn401: false });
    expect(apiMock).toHaveBeenCalledWith("/traces?mine=1&limit=20", { redirectOn401: false });
  });

  it("renders empty lists, without throwing, while the endpoints do not exist", async () => {
    apiMock.mockRejectedValue(new ApiError(404, "Not Found"));
    const { result } = renderHook(() => useThreads(true));
    await waitFor(() => expect(apiMock).toHaveBeenCalledTimes(2));
    expect(result.current).toEqual({ saved: [], recent: [] });
  });

  it("does not fetch when signed out", () => {
    renderHook(() => useThreads(false));
    expect(apiMock).not.toHaveBeenCalled();
  });

  it("refetches on the threads-changed event", async () => {
    apiMock.mockResolvedValue([]);
    renderHook(() => useThreads(true));
    await waitFor(() => expect(apiMock).toHaveBeenCalledTimes(2));
    act(() => notifyThreadsChanged());
    await waitFor(() => expect(apiMock).toHaveBeenCalledTimes(4));
  });
});
