import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { AdminAnswerStats } from "../../api/types";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn() };
});
import { api } from "../../api/client";

import { AnswerQuality } from "./AnswerQuality";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const STATS: AdminAnswerStats = {
  days: 7,
  since: "2026-10-26T00:00:00Z",
  total: 40,
  by_status: { confirmed: 30, replaced: 6, flagged: 3, appended: 1 },
  reasons: { unresolved_citation: 5, regenerated: 6, page_only: 2 },
  regenerated: 6,
  truncated: false,
  per_day: [
    { day: "2026-11-01", total: 10, flagged: 1, replaced: 2 },
    { day: "2026-11-02", total: 30, flagged: 2, replaced: 4 },
  ],
};

describe("AnswerQuality", () => {
  it("renders counts by outcome and reason from GET /admin/answer-stats", async () => {
    apiMock.mockResolvedValue(STATS);
    render(<AnswerQuality />);
    expect(await screen.findByRole("table", { name: "Answers by outcome" })).toBeTruthy();
    expect(apiMock).toHaveBeenCalledWith("/admin/answer-stats?days=7");
    const outcome = screen.getByRole("table", { name: "Answers by outcome" });
    expect(outcome.textContent).toContain("confirmed");
    expect(outcome.textContent).toContain("75.0%"); // 30 of 40
    const reasons = screen.getByRole("table", { name: "Answers by reason" });
    expect(reasons.textContent).toContain("unresolved_citation");
    expect(screen.getByRole("table", { name: "Answers by day" })).toBeTruthy();
  });

  it("switching the window refetches with the chosen number of days", async () => {
    apiMock.mockResolvedValue(STATS);
    render(<AnswerQuality />);
    await screen.findByRole("table", { name: "Answers by outcome" });
    fireEvent.click(screen.getByRole("radio", { name: "30 days" }));
    await waitFor(() => expect(apiMock).toHaveBeenCalledWith("/admin/answer-stats?days=30"));
  });

  it("says admin role required on 403, and 'not available yet' on 404", async () => {
    apiMock.mockRejectedValueOnce(new ApiError(403, "no"));
    render(<AnswerQuality />);
    expect(await screen.findByText("Admin role required.")).toBeTruthy();
    cleanup();
    apiMock.mockRejectedValueOnce(new ApiError(404, "nf"));
    render(<AnswerQuality />);
    expect(await screen.findByText("Answer stats are not available yet")).toBeTruthy();
  });

  it("shows an error state for any other failure, and an empty reasons row", async () => {
    apiMock.mockRejectedValueOnce(new Error("boom"));
    render(<AnswerQuality />);
    expect(await screen.findByText("Could not load answer stats")).toBeTruthy();
    cleanup();
    apiMock.mockResolvedValueOnce({ ...STATS, reasons: {}, total: 0, per_day: [] });
    render(<AnswerQuality />);
    expect(await screen.findByText("No reasons recorded in this window.")).toBeTruthy();
  });
});
