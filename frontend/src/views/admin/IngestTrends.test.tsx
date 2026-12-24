import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { DocsProcessedBucket, IngestTrends as IngestTrendsData } from "../../api/types";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, getIngestTrends: vi.fn() };
});
import { getIngestTrends } from "../../api/client";

import { IngestTrends, buildTrendModel } from "./IngestTrends";

const getIngestTrendsMock = vi.mocked(getIngestTrends);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const DATA: IngestTrendsData = {
  weeks: 8,
  window_start: "2026-05-18T00:00:00Z",
  gates: [
    {
      source_type: "textbook",
      language: "ru",
      stage: "ocr",
      metric: "cer",
      measured: 0.031,
      threshold: 0.05,
      passing: true,
      marginal: false,
      trust: "T1-transferred",
      eval_run_id: "run-1",
      updated_at: "2026-07-10T00:00:00Z",
    },
    {
      // null measured AND threshold — must render without crashing.
      source_type: "report",
      language: "en",
      stage: "extraction",
      metric: "f1",
      measured: null,
      threshold: null,
      passing: false,
      marginal: false,
      trust: "seed-unevidenced",
      eval_run_id: null,
      updated_at: null,
    },
    {
      // OI-182: PASSED, but inside the 0.01 margin — the claim plane degrades this cell, so
      // the row must NOT render as a green "lit". standard/en modality 0.8599 vs 0.85 is one
      // of the three readings the guard was built for.
      source_type: "standard",
      language: "en",
      stage: "extraction",
      metric: "modality_accuracy",
      measured: 0.8599,
      threshold: 0.85,
      passing: true,
      marginal: true,
      trust: "T1-transferred",
      eval_run_id: "run-2",
      updated_at: "2026-07-10T00:00:00Z",
    },
  ],
  docs_processed: [
    { week: "2026-06-29", source_type: "textbook", language: "ru", count: 12 },
    { week: "2026-06-29", source_type: "report", language: "en", count: 4 },
    { week: "2026-07-06", source_type: "textbook", language: "ru", count: 9 },
  ],
  queue_depth: {
    jobs: [
      { stage: "extract", status: "queued", count: 5 },
      { stage: "embed", status: "running", count: 2 },
    ],
    review_items: [{ kind: "entity_merge", status: "open", count: 3 }],
  },
};

describe("buildTrendModel", () => {
  it("pivots flat weekly buckets into a (week × stratum) matrix", () => {
    const m = buildTrendModel(DATA.docs_processed);
    expect(m.weeks).toEqual(["2026-06-29", "2026-07-06"]);
    expect(m.series.map((s) => s.label)).toEqual(["report · en", "textbook · ru"]);
    // week 0: report·en = 4, textbook·ru = 12 ; week 1: report·en = 0, textbook·ru = 9
    expect(m.values).toEqual([
      [4, 12],
      [0, 9],
    ]);
  });

  it("returns empty structures for no buckets", () => {
    expect(buildTrendModel([])).toEqual({ weeks: [], series: [], values: [] });
  });

  it("assigns a distinct color to every stratum past the palette (no i%len collisions)", () => {
    // source_type is an 11-value enum × 2 languages = 22 strata — well beyond
    // the fixed 6-token palette that used to cycle and collide identical fills.
    const sourceTypes = [
      "textbook",
      "report",
      "paper",
      "manual",
      "memo",
      "slides",
      "email",
      "spec",
      "note",
      "dataset",
      "transcript",
    ];
    const buckets: DocsProcessedBucket[] = [];
    for (const st of sourceTypes) {
      for (const lang of ["ru", "en"]) {
        buckets.push({ week: "2026-06-29", source_type: st, language: lang, count: 1 });
      }
    }
    const m = buildTrendModel(buckets);
    expect(m.series).toHaveLength(22);
    const colors = m.series.map((s) => s.color);
    // every stratum gets a unique fill
    expect(new Set(colors).size).toBe(colors.length);
  });
});

describe("IngestTrends", () => {
  it("shows a spinner while the request is in flight", async () => {
    getIngestTrendsMock.mockImplementation(() => new Promise(() => {}));
    render(<IngestTrends />);
    await waitFor(() =>
      expect(screen.getByRole("status", { name: "Loading ingest trends" })).toBeTruthy(),
    );
  });

  it("renders the docs-processed chart from the mocked weekly series", async () => {
    getIngestTrendsMock.mockResolvedValue(DATA);
    const { container } = render(<IngestTrends />);
    // The stacked-bar chart is an inline SVG (role=img) with one <rect> per
    // non-zero stratum segment.
    const chart = await screen.findByRole("img", {
      name: /Documents processed per week/i,
    });
    expect(chart).toBeTruthy();
    expect(container.querySelectorAll("rect[data-series]").length).toBeGreaterThan(0);
    // legend labels the strata
    expect(screen.getByText("textbook · ru")).toBeTruthy();
  });

  it("renders the gate matrix as current-state rows, including null measured/threshold", async () => {
    getIngestTrendsMock.mockResolvedValue(DATA);
    render(<IngestTrends />);
    const table = await screen.findByRole("table", { name: "Gate pass-rate current state" });
    const scoped = within(table);
    expect(scoped.getByText("cer")).toBeTruthy();
    expect(scoped.getByText("0.031")).toBeTruthy();
    // the null-measured/threshold row: em-dash placeholders + a fail state
    expect(scoped.getByText("f1")).toBeTruthy();
    expect(scoped.getAllByText("—").length).toBeGreaterThanOrEqual(2);
    expect(scoped.getByText("lit")).toBeTruthy();
    expect(scoped.getByText("fail")).toBeTruthy();
  });

  it("renders a hairline pass as lit-marginal, not as a green pass (OI-182)", async () => {
    // The admin UI showing a green gate for a cell the claim plane degrades is the exact
    // visible-in-one-surface / invisible-in-another failure OI-29 exists to prevent.
    getIngestTrendsMock.mockResolvedValue(DATA);
    render(<IngestTrends />);
    const table = await screen.findByRole("table", { name: "Gate pass-rate current state" });
    const scoped = within(table);
    expect(scoped.getByText("modality_accuracy")).toBeTruthy();
    expect(scoped.getByText("lit-marginal")).toBeTruthy();
    // and the instrument behind every row is named (OI-192)
    expect(scoped.getAllByText("T1-transferred").length).toBe(2);
    expect(scoped.getByText("seed-unevidenced")).toBeTruthy();
  });

  it("rolls up job and review queue depth", async () => {
    getIngestTrendsMock.mockResolvedValue(DATA);
    render(<IngestTrends />);
    const jobs = await screen.findByRole("table", { name: "Job queue depth" });
    expect(within(jobs).getByText("extract")).toBeTruthy();
    expect(within(jobs).getByText("queued")).toBeTruthy();
    const review = screen.getByRole("table", { name: "Review queue depth" });
    expect(within(review).getByText("entity_merge")).toBeTruthy();
  });

  it("shows an empty state when nothing was processed in the window", async () => {
    getIngestTrendsMock.mockResolvedValue({
      ...DATA,
      docs_processed: [],
    });
    render(<IngestTrends />);
    expect(await screen.findByText("No documents processed yet")).toBeTruthy();
  });

  it("shows an error state with retry on failure", async () => {
    getIngestTrendsMock.mockRejectedValue(new Error("boom"));
    render(<IngestTrends />);
    expect(await screen.findByText("Could not load ingest trends")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry" })).toBeTruthy();
  });

  it("shows an admin-only state on 403", async () => {
    getIngestTrendsMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<IngestTrends />);
    expect(await screen.findByText("Admin access required")).toBeTruthy();
  });

  // --- OI-35 review fix: surface the per-section `truncated` flags
  // (silent-degradation-discoverability) --
  describe("truncation notices", () => {
    it("shows a docs-processed truncation notice (role=status) when that section is capped", async () => {
      getIngestTrendsMock.mockResolvedValue({
        ...DATA,
        truncated: { gates: false, docs_processed: true, jobs: false, review_items: false },
      });
      render(<IngestTrends />);
      const notice = await screen.findByText(/truncated at the display cap/i);
      expect(notice.getAttribute("role")).toBe("status");
    });

    it("shows independent notices for gates, jobs, and review_items when each is capped", async () => {
      getIngestTrendsMock.mockResolvedValue({
        ...DATA,
        truncated: { gates: true, docs_processed: false, jobs: true, review_items: true },
      });
      render(<IngestTrends />);
      const notices = await screen.findAllByText(/truncated at the display cap/i);
      expect(notices).toHaveLength(3);
      notices.forEach((n) => expect(n.getAttribute("role")).toBe("status"));
    });

    it("shows no truncation notice when nothing is capped", async () => {
      getIngestTrendsMock.mockResolvedValue({
        ...DATA,
        truncated: { gates: false, docs_processed: false, jobs: false, review_items: false },
      });
      render(<IngestTrends />);
      await screen.findByRole("table", { name: "Gate pass-rate current state" });
      expect(screen.queryByText(/truncated at the display cap/i)).toBeNull();
    });

    it("shows no truncation notice when `truncated` is undefined (older fixtures)", async () => {
      getIngestTrendsMock.mockResolvedValue(DATA);
      render(<IngestTrends />);
      await screen.findByRole("table", { name: "Gate pass-rate current state" });
      expect(screen.queryByText(/truncated at the display cap/i)).toBeNull();
    });
  });
});
