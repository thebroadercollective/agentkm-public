import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { EvalReport, EvalRunSummary } from "../../api/types";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, listEvalRuns: vi.fn(), getEvalRun: vi.fn() };
});
import { getEvalRun, listEvalRuns } from "../../api/client";

import { Eval } from "./Eval";

const listEvalRunsMock = vi.mocked(listEvalRuns);
const getEvalRunMock = vi.mocked(getEvalRun);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const RUNS: EvalRunSummary[] = [
  {
    run_id: "run-older",
    created_at: "2026-07-01T00:00:00Z",
    harness_version: "1.2.0",
    suites: ["extraction"],
    config_hash: "cfg1",
  },
  {
    run_id: "run-newer",
    created_at: "2026-07-11T00:00:00Z",
    harness_version: "1.2.0",
    suites: ["extraction", "retrieval"],
    config_hash: "cfg2",
  },
  {
    // malformed: null index fields must render (created_at -> "—"), sorts last.
    run_id: "run-broken",
    created_at: null,
    harness_version: null,
    suites: [],
    config_hash: null,
  },
];

const REPORT: EvalReport = {
  run_id: "run-newer",
  created_at: "2026-07-11T00:00:00Z",
  harness_version: "1.2.0",
  config_hash: "cfg2hash",
  suites: [
    {
      suite: "extraction",
      gold_manifest: { content_hash: "abcdef0123456789deadbeef" },
      adapter: {},
      scores: { f1: 0.82, precision: 0.9 },
      gates: [
        {
          gate: "extraction_f1",
          metric: "f1",
          threshold: 0.75,
          measured: 0.82,
          passing: true,
          stratum: null,
        },
        {
          gate: "extraction_f1",
          metric: "f1",
          threshold: 0.75,
          measured: 0.61,
          passing: false,
          stratum: { source_type: "report", language: "en" },
        },
      ],
    },
  ],
};

describe("Eval", () => {
  it("shows a spinner while the run index is in flight", async () => {
    listEvalRunsMock.mockImplementation(() => new Promise(() => {}));
    render(<Eval />);
    await waitFor(() =>
      expect(screen.getByRole("status", { name: "Loading eval runs" })).toBeTruthy(),
    );
  });

  it("lists runs newest-first with null-dated runs last", async () => {
    listEvalRunsMock.mockResolvedValue(RUNS);
    render(<Eval />);
    const table = await screen.findByRole("table", { name: "Eval runs, newest first" });
    // Clickable Table rows carry role="button" (not "row"); read them in order.
    const rows = within(table).getAllByRole("button");
    const order = rows.map((r) => within(r).getByText(/^run-/).textContent);
    expect(order).toEqual(["run-newer", "run-older", "run-broken"]);
    // malformed run's null created_at renders as an em-dash
    expect(within(rows[2]).getByText("—")).toBeTruthy();
  });

  it("opens a run and renders suites with the gold hash and gate-fail styling", async () => {
    listEvalRunsMock.mockResolvedValue(RUNS);
    getEvalRunMock.mockResolvedValue(REPORT);
    render(<Eval />);
    fireEvent.click(await screen.findByText("run-newer"));

    // suite name + M28 gold content hash (truncated)
    expect(await screen.findByRole("heading", { name: "extraction" })).toBeTruthy();
    expect(screen.getByText(/gold abcdef012345/)).toBeTruthy();

    // gate-fail styling: both a passing and a failing gate badge render
    const gatesTable = screen.getByRole("table", { name: "extraction gates" });
    expect(within(gatesTable).getByText("pass")).toBeTruthy();
    expect(within(gatesTable).getByText("fail")).toBeTruthy();

    // the measured-vs-threshold chart rendered as an inline SVG
    expect(screen.getByRole("img", { name: /extraction — measured vs threshold/i })).toBeTruthy();
    expect(getEvalRunMock).toHaveBeenCalledWith("run-newer");
  });

  it("ignores a stale run response (open A then B; A resolves last)", async () => {
    listEvalRunsMock.mockResolvedValue(RUNS);
    const reportOlder: EvalReport = { ...REPORT, run_id: "run-older", config_hash: "OLDERHASH" };
    const reportNewer: EvalReport = { ...REPORT, run_id: "run-newer", config_hash: "NEWERHASH" };
    let resolveOlder!: (r: EvalReport) => void;
    let resolveNewer!: (r: EvalReport) => void;
    getEvalRunMock.mockImplementation((id: string) =>
      id === "run-older"
        ? new Promise<EvalReport>((res) => {
            resolveOlder = res;
          })
        : new Promise<EvalReport>((res) => {
            resolveNewer = res;
          }),
    );
    render(<Eval />);
    fireEvent.click(await screen.findByText("run-older")); // open A
    fireEvent.click(screen.getByText("run-newer")); // open B (current selection)
    resolveNewer(reportNewer);
    expect(await screen.findByText("NEWERHASH")).toBeTruthy();
    resolveOlder(reportOlder); // stale A resolves last — must be ignored
    await waitFor(() => expect(screen.queryByText("OLDERHASH")).toBeNull());
    expect(screen.getByText("NEWERHASH")).toBeTruthy();
  });

  it("surfaces an error when opening a run fails, keeping the list usable", async () => {
    listEvalRunsMock.mockResolvedValue(RUNS);
    getEvalRunMock.mockRejectedValue(new Error("bad report"));
    render(<Eval />);
    fireEvent.click(await screen.findByText("run-newer"));
    expect(await screen.findByText(/Could not open run/)).toBeTruthy();
  });

  it("shows an empty state when there are no runs", async () => {
    listEvalRunsMock.mockResolvedValue([]);
    render(<Eval />);
    expect(await screen.findByText("No eval runs yet")).toBeTruthy();
  });

  it("shows an error state with retry when the index fails", async () => {
    listEvalRunsMock.mockRejectedValue(new Error("down"));
    render(<Eval />);
    expect(await screen.findByText("Could not load eval runs")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("shows an admin-only state on 403", async () => {
    listEvalRunsMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Eval />);
    expect(await screen.findByText("Admin access required")).toBeTruthy();
  });
});
