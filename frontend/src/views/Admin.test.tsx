import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import type { AdminJobs, QuarantineDoc } from "../api/types";
import { JobsTable } from "../components/JobsTable";
import { Admin } from "./Admin";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, api: vi.fn() };
});
import { api } from "../api/client";

const apiMock = vi.mocked(api);

// The tab-shell tests exercise the SHELL (lazy-mount + switch), so mock the five Phase-B tab
// modules — selection stays deterministic and fast and doesn't depend on each tab's data
// (their real behavior is covered by their own component tests). Quarantine/Jobs are NOT
// mocked, so those tests still exercise the real components.
vi.mock("./admin/IngestTrends", () => ({ IngestTrends: () => "ingest-trends-panel" }));
vi.mock("./admin/Eval", () => ({ Eval: () => "eval-panel" }));
vi.mock("./admin/Thresholds", () => ({ Thresholds: () => "thresholds-panel" }));
vi.mock("./admin/Reports", () => ({ Reports: () => "reports-panel" }));
vi.mock("./admin/Users", () => ({ Users: () => "users-panel" }));
// W11-DEL DEL-7: the documents screen's own behaviour is Documents.test.tsx's.
vi.mock("./admin/Documents", () => ({ Documents: () => "documents-panel" }));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

const quarantine: QuarantineDoc[] = [
  {
    doc_id: "d-1",
    filename: "broken.pdf",
    status: "quarantined",
    quarantine_code: "ocr_failed",
    quarantined_at: "2026-07-09T10:00:00Z",
    // OI-67: GET /admin/quarantine always emits these two; NULL on non-flagged rows.
    extract_gate: null,
    flagged_at: null,
    regions: [{ page_start: 3, page_end: 7, reason: "garbled OCR", region_status: "quarantined" }],
    chunk_count: 12,
  },
  {
    doc_id: "d-2",
    filename: "bad.docx",
    status: "rejected",
    quarantine_code: "unsupported_format",
    quarantined_at: "2026-07-08T10:00:00Z",
    extract_gate: null,
    flagged_at: null,
    regions: [],
    chunk_count: 0,
  },
];

const jobs: AdminJobs = {
  jobs: {
    identify: { queued: 3, running: 1, done: 0, failed: 2 },
    embed: { queued: 0, running: 0, done: 40, failed: 0 },
  },
  oldest_queued: {
    identify: { run_after: "2026-07-10T08:58:30Z", age_seconds: 90.2 },
  },
  failures: [
    {
      job_id: 17,
      stage: "identify",
      doc_id: "d-1",
      error: "boom",
      attempts: 3,
      outage_requeues: 0, // plan OUTAGE Row 2: REQUIRED (deliberate same-commit edit)
      updated_at: "2026-07-10T09:00:00Z",
    },
  ],
  // plan OUTAGE Row 2 (H): REQUIRED — one held document, one held queued identify job
  held: { documents: 1, jobs_by_stage: { identify: 1 } },
};

/** Route /admin/* calls to fixtures; returns mock for call-inspection. */
function routeApi() {
  apiMock.mockImplementation((path: string, options?: { method?: string }) => {
    if (path === "/admin/quarantine") return Promise.resolve(quarantine);
    if (path === "/admin/jobs") return Promise.resolve(jobs);
    if (path.startsWith("/admin/quarantine/") && options?.method === "POST") {
      return Promise.resolve({ enqueued: true });
    }
    return Promise.reject(new Error(`unexpected ${path}`));
  });
}

describe("Admin", () => {
  it("renders the quarantine table with reason codes and region drill-down", async () => {
    routeApi();
    render(<Admin pollMs={100000} />);
    expect(await screen.findByText("broken.pdf")).toBeTruthy();
    expect(screen.getByText("ocr_failed")).toBeTruthy();
    expect(screen.getByText("bad.docx")).toBeTruthy();
    // regions hidden until expanded
    expect(screen.queryByText(/garbled OCR/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /1 region/ }));
    expect(screen.getByText(/garbled OCR/)).toBeTruthy();
    expect(screen.getByText(/3–7/)).toBeTruthy();
  });

  it("filters quarantine rows by status", async () => {
    routeApi();
    render(<Admin pollMs={100000} />);
    await screen.findByText("broken.pdf");
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "rejected" } });
    expect(screen.queryByText("broken.pdf")).toBeNull();
    expect(screen.getByText("bad.docx")).toBeTruthy();
  });

  it("re-run button confirms then POSTs the rerun endpoint", async () => {
    routeApi();
    const confirmMock = vi.fn().mockReturnValue(true);
    vi.stubGlobal("confirm", confirmMock);
    render(<Admin pollMs={100000} />);
    await screen.findByText("broken.pdf");
    fireEvent.click(screen.getAllByRole("button", { name: /re-run/i })[0]);
    expect(confirmMock).toHaveBeenCalled();
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith("/admin/quarantine/d-1/rerun", { method: "POST" }),
    );
  });

  it("does not POST when the confirm dialog is cancelled", async () => {
    routeApi();
    vi.stubGlobal("confirm", vi.fn().mockReturnValue(false));
    render(<Admin pollMs={100000} />);
    await screen.findByText("broken.pdf");
    fireEvent.click(screen.getAllByRole("button", { name: /re-run/i })[0]);
    expect(apiMock.mock.calls.filter(([p]) => (p as string).endsWith("/rerun"))).toHaveLength(0);
  });

  it("renders the jobs stage×status grid and failures, and polls", async () => {
    routeApi();
    render(<Admin pollMs={30} />);
    fireEvent.click(screen.getByRole("tab", { name: "Jobs" }));
    const jobsTable = await screen.findByRole("table", { name: /jobs/i });
    const identifyRow = within(jobsTable).getByText("identify").closest("tr")!;
    expect(within(identifyRow as HTMLElement).getByText("3")).toBeTruthy(); // queued
    expect(within(identifyRow as HTMLElement).getByText("90 s")).toBeTruthy();
    // plan OUTAGE Row 2 (H): the held suffix is its own element beside the age
    expect(within(identifyRow as HTMLElement).getByText("held 1")).toBeTruthy();
    const embedRow = within(jobsTable).getByText("embed").closest("tr")!;
    expect(within(embedRow as HTMLElement).queryByText(/held/)).toBeNull();
    expect(screen.getByText("boom")).toBeTruthy();
    const jobCalls = () => apiMock.mock.calls.filter(([p]) => p === "/admin/jobs").length;
    const before = jobCalls();
    await waitFor(() => expect(jobCalls()).toBeGreaterThan(before));
  });

  it("recovers after a transient jobs poll failure (T9-DA-1)", async () => {
    let jobsCalls = 0;
    apiMock.mockImplementation((path: string) => {
      if (path === "/admin/quarantine") return Promise.resolve(quarantine);
      if (path === "/admin/jobs") {
        jobsCalls += 1;
        return jobsCalls === 1
          ? Promise.reject(new Error("connection refused"))
          : Promise.resolve(jobs);
      }
      return Promise.reject(new Error(`unexpected ${path}`));
    });
    render(<Admin pollMs={30} initialTab="jobs" />);
    // transient failure shows an inline banner; the shell (tab bar) survives
    expect(await screen.findByText(/connection refused/)).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Quarantine" })).toBeTruthy();
    // the next successful poll restores the jobs table and clears the banner
    expect(await screen.findByRole("table", { name: /jobs/i })).toBeTruthy();
    await waitFor(() => expect(screen.queryByText(/connection refused/)).toBeNull());
  });

  it("shows an admin-required message on 403 (Quarantine tab, active by default)", async () => {
    apiMock.mockRejectedValue(new ApiError(403, "admin role required"));
    render(<Admin pollMs={100000} />);
    expect(await screen.findByText(/admin role required/i)).toBeTruthy();
  });
});

describe("Admin tab shell", () => {
  it("renders all twelve tabs, Quarantine active by default", async () => {
    routeApi();
    render(<Admin pollMs={100000} />);
    const tabs = [
      "Quarantine",
      "Documents",
      "Jobs",
      "Ingest trends",
      "Eval",
      "Thresholds",
      "Reports",
      "Users",
      "Answer quality",
      "System health",
      "Health",
      "Disagreements",
    ];
    for (const label of tabs) {
      expect(screen.getByRole("tab", { name: label })).toBeTruthy();
    }
    expect(screen.getByRole("tab", { name: "Quarantine" }).getAttribute("aria-selected")).toBe(
      "true",
    );
    await screen.findByText("broken.pdf");
  });

  // The five Phase-B tabs are now real lazy-loaded components (Wave 6a B7/B8/B9). The shell
  // test proves selection lazy-mounts the component (it issues its own fetch) and swaps out
  // the prior panel — the tabs' data/behavior are covered by their own component tests.
  it("lazy-loads a Phase-B tab on selection", async () => {
    routeApi();
    render(<Admin pollMs={100000} />);
    await screen.findByText("broken.pdf");
    fireEvent.click(screen.getByRole("tab", { name: "Thresholds" }));
    expect(await screen.findByText("thresholds-panel")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Thresholds" }).getAttribute("aria-selected")).toBe(
      "true",
    );
    expect(screen.queryByText("broken.pdf")).toBeNull();
  });

  it("lazy-loads the remaining Phase-B tabs (Ingest Trends, Eval, Reports, Users)", async () => {
    routeApi();
    render(<Admin pollMs={100000} />);
    await screen.findByText("broken.pdf");
    fireEvent.click(screen.getByRole("tab", { name: "Ingest trends" }));
    expect(await screen.findByText("ingest-trends-panel")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Eval" }));
    expect(await screen.findByText("eval-panel")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Reports" }));
    expect(await screen.findByText("reports-panel")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Users" }));
    expect(await screen.findByText("users-panel")).toBeTruthy();
  });

  it("lazy-loads the Documents tab (W11-DEL DEL-7) on selection", async () => {
    routeApi();
    render(<Admin pollMs={100000} />);
    await screen.findByText("broken.pdf");
    fireEvent.click(screen.getByRole("tab", { name: "Documents" }));
    expect(await screen.findByText("documents-panel")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Documents" }).getAttribute("aria-selected")).toBe(
      "true",
    );
  });

  it("supports an initialTab override (deep-linking)", async () => {
    routeApi();
    render(<Admin pollMs={100000} initialTab="jobs" />);
    expect(await screen.findByRole("table", { name: /jobs/i })).toBeTruthy();
  });

  it("KNOWN-WORSE: no held jobs -> no held text in any row", () => {
    render(<JobsTable jobs={{ ...jobs, held: { documents: 0, jobs_by_stage: {} } }} />);
    const grid = screen.getByRole("table", { name: /jobs by stage/i });
    expect(within(grid).queryByText(/held/)).toBeNull();
    expect(within(grid).getByText("90 s")).toBeTruthy();
  });

  it("prints a failure's free claims beside its attempts (plan OUTAGE Row 2)", () => {
    const withFree: AdminJobs = {
      ...jobs,
      failures: [{ ...jobs.failures[0], attempts: 3, outage_requeues: 1 }],
    };
    render(<JobsTable jobs={withFree} />);
    const failures = screen.getByRole("table", { name: /recent failures/i });
    const free = within(failures).getByText("(1 free)");
    expect(free.closest("td")!.textContent).toBe("3 (1 free)");
    cleanup();
    render(<JobsTable jobs={jobs} />);
    const plain = screen.getByRole("table", { name: /recent failures/i });
    expect(within(plain).queryByText(/free/)).toBeNull();
  });
});
