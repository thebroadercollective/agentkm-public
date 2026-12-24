import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { BurninStatus, WeeklyReportPayload, WeeklyReportSummary } from "../../api/types";
import { Reports } from "./Reports";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    listWeeklyReports: vi.fn(),
    getWeeklyReport: vi.fn(),
    generateWeeklyReport: vi.fn(),
    getBurninStatus: vi.fn(),
    promoteBurnin: vi.fn(),
  };
});
import {
  generateWeeklyReport,
  getBurninStatus,
  getWeeklyReport,
  listWeeklyReports,
  promoteBurnin,
} from "../../api/client";

const listMock = vi.mocked(listWeeklyReports);
const getReportMock = vi.mocked(getWeeklyReport);
const generateMock = vi.mocked(generateWeeklyReport);
const burninMock = vi.mocked(getBurninStatus);
const promoteMock = vi.mocked(promoteBurnin);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const SUMMARY: WeeklyReportSummary = {
  report_id: "wr-1",
  report_type: "weekly",
  period_start: "2026-07-06T00:00:00Z",
  period_end: "2026-07-13T00:00:00Z",
  generator_version: "v1",
  generated_by: "alice",
  created_at: "2026-07-13T09:00:00Z",
};

const REPORT: WeeklyReportPayload = {
  ...SUMMARY,
  payload: {
    docs_processed: { total: 42, by_status: { ready: 40, quarantined: 2 } },
    gate_pass_rates: {
      total: 6,
      passing: 5,
      pass_rate: 0.833,
      strata: [
        {
          source_type: "textbook",
          language: "en",
          stage: "extract",
          metric: "precision",
          measured: 0.9,
          threshold: 0.85,
          passing: true,
        },
      ],
    },
    queue_depths: { jobs: { extract: 3 }, review_items: { entity_merge: 1 } },
    tension_precision: {
      precision: 0.72,
      sample_size: 55,
      window: {
        weeks: 4,
        min_adjudications: 50,
        basis: "adjudications",
        size: 55,
        start: "2026-06-15T00:00:00Z",
      },
      threshold: 0.7,
      promotable: true,
    },
  },
};

/** Below-gate burn-in with a null precision variant toggle. */
function burninStatus(over: Partial<BurninStatus> = {}): BurninStatus {
  return {
    precision: 0.55,
    sample_size: 30,
    window: {
      weeks: 4,
      min_adjudications: 50,
      basis: "weeks",
      size: 30,
      start: "2026-06-15T00:00:00Z",
    },
    threshold: 0.7,
    promotable: false,
    candidates: [
      { tension_id: "t-low", ttype: "hard", impact: 2.0 },
      { tension_id: "t-high", ttype: "hard", impact: 9.0 },
    ],
    ...over,
  };
}

/** Default happy-path mocks; individual tests override. */
function mockAll() {
  listMock.mockResolvedValue([SUMMARY]);
  getReportMock.mockResolvedValue(REPORT);
  generateMock.mockResolvedValue(REPORT);
  burninMock.mockResolvedValue(burninStatus());
}

// --- Weekly panel -----------------------------------------------------------
describe("Reports — weekly panel", () => {
  it("shows a spinner while the report list loads", () => {
    listMock.mockReturnValue(new Promise(() => {}));
    burninMock.mockReturnValue(new Promise(() => {}));
    render(<Reports />);
    expect(screen.getByRole("status", { name: /Loading reports/ })).toBeTruthy();
  });

  it("renders the admin-only message on 403", async () => {
    listMock.mockRejectedValue(new ApiError(403, "forbidden"));
    burninMock.mockReturnValue(new Promise(() => {}));
    render(<Reports />);
    expect(await screen.findByText(/Weekly reports are restricted/)).toBeTruthy();
  });

  it("surfaces a load error with a retry", async () => {
    listMock.mockRejectedValue(new Error("boom"));
    burninMock.mockReturnValue(new Promise(() => {}));
    render(<Reports />);
    expect(await screen.findByText(/Couldn't load reports: boom/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeTruthy();
  });

  it("shows an empty state and still offers Generate now", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockReturnValue(new Promise(() => {}));
    render(<Reports />);
    expect(await screen.findByText(/No weekly reports yet/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Generate now/ })).toBeTruthy();
  });

  it("ignores a stale weekly-report response (open A then B; A resolves last)", async () => {
    const summaryA: WeeklyReportSummary = { ...SUMMARY, report_id: "wr-A" };
    const summaryB: WeeklyReportSummary = { ...SUMMARY, report_id: "wr-B" };
    listMock.mockResolvedValue([summaryA, summaryB]);
    burninMock.mockReturnValue(new Promise(() => {}));

    let resolveA!: (r: WeeklyReportPayload) => void;
    let resolveB!: (r: WeeklyReportPayload) => void;
    const reportA: WeeklyReportPayload = {
      ...REPORT,
      ...summaryA,
      payload: { ...REPORT.payload, docs_processed: { total: 111, by_status: {} } },
    };
    const reportB: WeeklyReportPayload = {
      ...REPORT,
      ...summaryB,
      payload: { ...REPORT.payload, docs_processed: { total: 222, by_status: {} } },
    };
    getReportMock.mockImplementation((id: string) =>
      id === "wr-A"
        ? new Promise<WeeklyReportPayload>((res) => {
            resolveA = res;
          })
        : new Promise<WeeklyReportPayload>((res) => {
            resolveB = res;
          }),
    );

    render(<Reports />);
    const viewButtons = await screen.findAllByRole("button", { name: /^View$/ });
    fireEvent.click(viewButtons[0]); // open A
    fireEvent.click(viewButtons[1]); // open B
    resolveB(reportB); // B (current selection) resolves first
    expect(await screen.findByText("222")).toBeTruthy();
    resolveA(reportA); // stale A resolves last — must be ignored
    await waitFor(() => expect(screen.queryByText("111")).toBeNull());
    expect(screen.getByText("222")).toBeTruthy();
  });

  it("renders the four FR-A3 items when a report is opened", async () => {
    mockAll();
    render(<Reports />);
    fireEvent.click(await screen.findByRole("button", { name: /^View$/ }));
    expect(await screen.findByText("Documents processed")).toBeTruthy();
    expect(screen.getByText("Gate pass rate")).toBeTruthy();
    expect(screen.getByText("Queue depths")).toBeTruthy();
    expect(screen.getByText(/Tension precision/)).toBeTruthy();
    expect(screen.getByText("42")).toBeTruthy(); // docs_processed total
    expect(getReportMock).toHaveBeenCalledWith("wr-1");
  });

  it("calls generateWeeklyReport when Generate now is clicked", async () => {
    mockAll();
    render(<Reports />);
    fireEvent.click(await screen.findByRole("button", { name: /Generate now/ }));
    await waitFor(() => expect(generateMock).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/Documents processed/)).toBeTruthy();
  });
});

// --- Burn-in panel ----------------------------------------------------------
describe("Reports — burn-in panel", () => {
  it("renders null precision as n/a, not 0", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(
      burninStatus({ precision: null, sample_size: 0, promotable: false }),
    );
    render(<Reports />);
    expect(await screen.findByText("n/a")).toBeTruthy();
    expect(screen.getByText("no sample")).toBeTruthy();
  });

  it("disables Promote below the gate", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus({ promotable: false }));
    render(<Reports />);
    const btn = await screen.findByRole("button", { name: /Promote \d+ candidate/ });
    expect((btn as HTMLButtonElement).disabled).toBe(true);
  });

  it("enables Promote above the gate and calls promoteBurnin", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus({ precision: 0.8, promotable: true }));
    promoteMock.mockResolvedValue({
      promoted: ["t-high"],
      count: 1,
      precision: 0.8,
      sample_size: 55,
    });
    render(<Reports />);
    const btn = await screen.findByRole("button", { name: /Promote \d+ candidate/ });
    expect((btn as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(btn);
    const dialog = await screen.findByRole("dialog", { name: /Promote burn-in/ });
    fireEvent.click(within(dialog).getByRole("button", { name: /Promote and audit/ }));
    await waitFor(() => expect(promoteMock).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(/Promoted 1 tension/)).toBeTruthy();
  });

  it("handles a 409 (not promotable yet)", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus({ precision: 0.8, promotable: true }));
    promoteMock.mockRejectedValue(new ApiError(409, "not promotable"));
    render(<Reports />);
    fireEvent.click(await screen.findByRole("button", { name: /Promote \d+ candidate/ }));
    const dialog = await screen.findByRole("dialog", { name: /Promote burn-in/ });
    fireEvent.click(within(dialog).getByRole("button", { name: /Promote and audit/ }));
    expect(await screen.findByText(/Not promotable yet/)).toBeTruthy();
  });

  it("renders the LIVE threshold (not a hardcoded 70%) in the 409 toast", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(
      burninStatus({ precision: 0.8, promotable: true, threshold: 0.6 }),
    );
    promoteMock.mockRejectedValue(new ApiError(409, "not promotable"));
    render(<Reports />);
    fireEvent.click(await screen.findByRole("button", { name: /Promote \d+ candidate/ }));
    const dialog = await screen.findByRole("dialog", { name: /Promote burn-in/ });
    fireEvent.click(within(dialog).getByRole("button", { name: /Promote and audit/ }));
    expect(await screen.findByText(/Not promotable yet — the ≥ 60\.0% gate/)).toBeTruthy();
  });

  it("renders the LIVE threshold in the disabled-Promote tooltip", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus({ promotable: false, threshold: 0.6 }));
    render(<Reports />);
    const btn = await screen.findByRole("button", { name: /Promote \d+ candidate/ });
    expect(btn.getAttribute("title")).toBe("The ≥ 60.0% gate isn't met yet.");
  });

  it("lists candidates impact-ordered (highest first)", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus());
    render(<Reports />);
    const table = await screen.findByRole("table", { name: /Promotion candidates/ });
    const firstDataRow = within(table).getAllByRole("row")[1];
    expect(within(firstDataRow).getByText("9.00")).toBeTruthy();
  });

  it("renders the admin-only message on 403", async () => {
    listMock.mockReturnValue(new Promise(() => {}));
    burninMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Reports />);
    expect(await screen.findByText(/Burn-in promotion is restricted/)).toBeTruthy();
  });

  it("surfaces a burn-in load error with a retry", async () => {
    listMock.mockReturnValue(new Promise(() => {}));
    burninMock.mockRejectedValue(new Error("down"));
    render(<Reports />);
    expect(await screen.findByText(/Couldn't load burn-in status: down/)).toBeTruthy();
  });

  // --- OI-35 review fix: surface the `truncated` flag (silent-degradation-discoverability) --
  it("shows a truncation notice (role=status) when the candidate list is capped", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus({ truncated: true }));
    render(<Reports />);
    const notice = await screen.findByText(/truncated at the display cap/i);
    expect(notice.getAttribute("role")).toBe("status");
  });

  it("does not show a truncation notice when the candidate list is not capped", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus({ truncated: false }));
    render(<Reports />);
    await screen.findByRole("table", { name: /Promotion candidates/ });
    expect(screen.queryByText(/truncated at the display cap/i)).toBeNull();
  });

  it("does not show a truncation notice when truncated is undefined (older fixtures)", async () => {
    listMock.mockResolvedValue([]);
    burninMock.mockResolvedValue(burninStatus());
    render(<Reports />);
    await screen.findByRole("table", { name: /Promotion candidates/ });
    expect(screen.queryByText(/truncated at the display cap/i)).toBeNull();
  });
});
