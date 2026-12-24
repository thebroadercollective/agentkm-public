import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import type { RecentTrace } from "../api/types";
import { fixtureTrace } from "../components/TraceTables.fixture";
import { fixtureSynthTrace } from "../components/inspector/inspector.fixture";
import { Inspector } from "./Inspector";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    api: vi.fn(),
    searchDocuments: vi.fn(),
    chunkView: vi.fn(() => new Promise(() => undefined)),
  };
});
import { api } from "../api/client";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/inspector/:traceId?" element={<Inspector />} />
      </Routes>
    </MemoryRouter>,
  );
}

const recent: RecentTrace[] = [
  { trace_id: "aaaa", ts: "2026-11-01T21:44:52Z", query: "How hot is a forge?", has_answer: true },
  { trace_id: "bbbb", ts: "2026-11-01T21:40:00Z", query: "Crashed question", has_answer: false },
];

/** Route the mocked api() by path: traces list vs one trace. */
function routeApi(handlers: { list?: () => Promise<unknown>; trace?: () => Promise<unknown> }) {
  apiMock.mockImplementation((path: string) => {
    if (path.startsWith("/traces?")) return (handlers.list ?? (() => Promise.resolve([])))();
    if (path.startsWith("/traces/"))
      return (handlers.trace ?? (() => Promise.resolve(fixtureTrace)))();
    return Promise.resolve([]);
  });
}

describe("Inspector", () => {
  it("fetches and renders the trace for /inspector/:traceId", async () => {
    routeApi({ trace: () => Promise.resolve(fixtureTrace) });
    renderAt(`/inspector/${fixtureTrace.trace_id}`);
    expect(apiMock).toHaveBeenCalledWith(`/traces/${fixtureTrace.trace_id}`);
    // the question heads the page (OI-782), the story and the detail tabs follow
    expect((await screen.findAllByText("температура плавления стали")).length).toBeGreaterThan(0);
    expect(screen.getByRole("heading", { name: "Retrieval" })).toBeTruthy();
    expect(screen.getByRole("tablist", { name: /trace details/i })).toBeTruthy();
    // probe panel is present
    expect(screen.getByLabelText(/^document$/i)).toBeTruthy();
  });

  it("shows the full question and the delivered answer above the retrieval story (OI-782)", async () => {
    routeApi({ trace: () => Promise.resolve(fixtureSynthTrace) });
    renderAt(`/inspector/${fixtureSynthTrace.trace_id}`);
    const question = await screen.findByText("At what temperature does steel melt?");
    const answer = screen.getByText(/Steel melts at about 1,450 °C/);
    const story = screen.getByRole("heading", { name: "Retrieval" });
    // document order: question, answer, then the story
    expect(
      question.compareDocumentPosition(answer) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(answer.compareDocumentPosition(story) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("numbers the fusion table with the answer's DELIVERED cite ids", async () => {
    routeApi({ trace: () => Promise.resolve(fixtureSynthTrace) });
    renderAt(`/inspector/${fixtureSynthTrace.trace_id}`);
    await screen.findByText("At what temperature does steel melt?");
    fireEvent.click(screen.getByRole("tab", { name: "Fusion" }));
    const selected = screen.getByRole("table", { name: /selected/i });
    expect(within(selected).getByText("[3]")).toBeTruthy(); // chunk-b: pages are [1], [2]
    expect(within(selected).getByText("[4]")).toBeTruthy();
  });

  it("without a traceId shows a lookup form that navigates to the trace", async () => {
    routeApi({ trace: () => Promise.resolve(fixtureTrace) });
    renderAt("/inspector");
    const input = screen.getByLabelText(/trace id/i);
    fireEvent.change(input, { target: { value: fixtureTrace.trace_id } });
    fireEvent.click(screen.getByRole("button", { name: /load/i }));
    expect((await screen.findAllByText("температура плавления стали")).length).toBeGreaterThan(0);
  });

  it("without a traceId explains the page and lists the user's recent questions", async () => {
    routeApi({ list: () => Promise.resolve(recent) });
    renderAt("/inspector");
    expect(screen.getByText(/Why did the system answer that way\?/)).toBeTruthy();
    expect(apiMock).toHaveBeenCalledWith("/traces?mine=1&limit=20");
    const link = await screen.findByRole("link", { name: /How hot is a forge\?/ });
    expect(link.getAttribute("href")).toBe("/inspector/aaaa");
    expect(screen.getByRole("link", { name: /Crashed question.*no answer/ })).toBeTruthy();
  });

  it("tolerates a server without the recent-traces route (404)", async () => {
    routeApi({ list: () => Promise.reject(new ApiError(404, "Not Found")) });
    renderAt("/inspector");
    expect(await screen.findByText(/Recent questions are not available/)).toBeTruthy();
  });

  it("says when the user has no questions yet", async () => {
    routeApi({ list: () => Promise.resolve([]) });
    renderAt("/inspector");
    expect(await screen.findByText(/No questions yet/)).toBeTruthy();
  });

  it("shows an error message when the trace is not found", async () => {
    routeApi({ trace: () => Promise.reject(new ApiError(404, "trace not found")) });
    renderAt("/inspector/00000000-0000-0000-0000-000000000000");
    expect(await screen.findByText(/Trace not found/)).toBeTruthy();
    expect(screen.getByText(/does not exist, or it belongs to another user/)).toBeTruthy();
  });

  it("shows the server's message for any other load failure", async () => {
    routeApi({ trace: () => Promise.reject(new ApiError(500, "boom")) });
    renderAt("/inspector/x");
    expect(await screen.findByText(/Could not load the trace/)).toBeTruthy();
  });
});
