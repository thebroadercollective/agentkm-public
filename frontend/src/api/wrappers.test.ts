// Wave 6a Task A1b: typed client wrappers for every endpoint in the plan's
// "Fixed interfaces" (docs/plans/wave-6a-product-polish.md). Table-driven:
// asserts each wrapper hits the right path + method (and body, for mutations).
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  BurninPromoteResult,
  BurninStatus,
  EvalReport,
  IngestTrends,
  WeeklyReportPayload,
} from "./types";
import {
  acknowledgeTension,
  demoteTensionVisibility,
  dismissTensionSpurious,
  getBurninStatus,
  getEntity,
  getEntityGraph,
  getEntityTensions,
  getEvalRun,
  getIngestTrends,
  getWeeklyReport,
  generateWeeklyReport,
  keepPageDiff,
  listAdminConfig,
  listAdminUsers,
  listEvalRuns,
  listTensions,
  listWeeklyReports,
  markTensionIrreconcilable,
  promoteBurnin,
  promoteTensionVisibility,
  publishPageDiff,
  resolveTension,
  searchEntities,
  setUserAdjudicate,
  suppressTensionAttribute,
  updateAdminConfig,
} from "./client";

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

function stubFetch(body: unknown = {}): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn().mockResolvedValue(jsonResponse(body));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("Browse / entity graph / search wrappers", () => {
  it("searchEntities builds the query string", async () => {
    const fetchMock = stubFetch([]);
    await searchEntities({ q: "acme", entity_class: "instance", limit: 20 });
    expect(fetchMock).toHaveBeenCalledWith(
      "/entities?q=acme&entity_class=instance&limit=20",
      expect.anything(),
    );
  });

  it("searchEntities omits absent params", async () => {
    const fetchMock = stubFetch([]);
    await searchEntities({});
    expect(fetchMock).toHaveBeenCalledWith("/entities", expect.anything());
  });

  it("getEntity hits GET /entities/{id}", async () => {
    const fetchMock = stubFetch({});
    await getEntity("e-1");
    expect(fetchMock).toHaveBeenCalledWith("/entities/e-1", expect.anything());
  });

  it("getEntityGraph defaults hops=1 and encodes the id", async () => {
    const fetchMock = stubFetch({});
    await getEntityGraph("e 1");
    expect(fetchMock).toHaveBeenCalledWith("/entities/e%201/graph?hops=1", expect.anything());
  });

  it("getEntityGraph passes hops=2", async () => {
    const fetchMock = stubFetch({});
    await getEntityGraph("e-1", 2);
    expect(fetchMock).toHaveBeenCalledWith("/entities/e-1/graph?hops=2", expect.anything());
  });

  it("getEntityTensions hits GET /entities/{id}/tensions", async () => {
    const fetchMock = stubFetch([]);
    await getEntityTensions("e-1");
    expect(fetchMock).toHaveBeenCalledWith("/entities/e-1/tensions", expect.anything());
  });
});

describe("Tensions adjudication completeness wrappers", () => {
  it("listTensions builds the filter query string (ttype/status/visibility/min_impact)", async () => {
    const fetchMock = stubFetch([]);
    await listTensions({ ttype: "hard", status: "open", visibility: "admin", min_impact: 5 });
    expect(fetchMock).toHaveBeenCalledWith(
      "/admin/tensions?ttype=hard&status=open&visibility=admin&min_impact=5",
      expect.anything(),
    );
  });

  it("listTensions with no filters hits the bare path", async () => {
    const fetchMock = stubFetch([]);
    await listTensions();
    expect(fetchMock).toHaveBeenCalledWith("/admin/tensions", expect.anything());
  });

  it("markTensionIrreconcilable POSTs {note}", async () => {
    const fetchMock = stubFetch({});
    await markTensionIrreconcilable("t-1", "n");
    expect(fetchMock).toHaveBeenCalledWith(
      "/tensions/t-1/mark-irreconcilable",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ note: "n" }) }),
    );
  });

  it("resolveTension POSTs {rationale, citation}", async () => {
    const fetchMock = stubFetch({});
    await resolveTension("t-1", { rationale: "r", citation: "c" });
    expect(fetchMock).toHaveBeenCalledWith(
      "/tensions/t-1/resolve",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ rationale: "r", citation: "c" }),
      }),
    );
  });

  it("suppressTensionAttribute POSTs {note}", async () => {
    const fetchMock = stubFetch({});
    await suppressTensionAttribute("t-1");
    expect(fetchMock).toHaveBeenCalledWith(
      "/tensions/t-1/suppress-attribute",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ note: undefined }) }),
    );
  });

  it("suppressTensionAttribute resolves the real backend shape (attribute_status, not status)", async () => {
    stubFetch({ tension_id: "t-1", attribute_id: "a-1", attribute_status: "suppressed" });
    const result = await suppressTensionAttribute("t-1");
    expect(result).toEqual({
      tension_id: "t-1",
      attribute_id: "a-1",
      attribute_status: "suppressed",
    });
  });

  // gate m5 — the remaining adjudication verbs, previously called raw.
  it.each([
    ["acknowledgeTension", acknowledgeTension, "acknowledge"],
    ["dismissTensionSpurious", dismissTensionSpurious, "dismiss-spurious"],
    ["promoteTensionVisibility", promoteTensionVisibility, "promote-visibility"],
    ["demoteTensionVisibility", demoteTensionVisibility, "demote-visibility"],
  ] as const)("%s POSTs /tensions/{id}/%s with {note}", async (_name, fn, verb) => {
    const fetchMock = stubFetch({});
    await fn("t-1", "why");
    expect(fetchMock).toHaveBeenCalledWith(
      `/tensions/t-1/${verb}`,
      expect.objectContaining({ method: "POST", body: JSON.stringify({ note: "why" }) }),
    );
  });

  it("acknowledgeTension encodes the id and omits an absent note as {}", async () => {
    const fetchMock = stubFetch({});
    await acknowledgeTension("t 1");
    expect(fetchMock).toHaveBeenCalledWith(
      "/tensions/t%201/acknowledge",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ note: undefined }) }),
    );
  });
});

describe("page_diff queue action wrappers (gate m5)", () => {
  it("publishPageDiff POSTs /review/{id}/publish", async () => {
    const fetchMock = stubFetch({});
    await publishPageDiff("pd-1");
    expect(fetchMock).toHaveBeenCalledWith(
      "/review/pd-1/publish",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("keepPageDiff POSTs /review/{id}/keep and encodes the id", async () => {
    const fetchMock = stubFetch({});
    await keepPageDiff("pd 2");
    expect(fetchMock).toHaveBeenCalledWith(
      "/review/pd%202/keep",
      expect.objectContaining({ method: "POST" }),
    );
  });
});

describe("Config / thresholds wrappers", () => {
  it("listAdminConfig hits GET /admin/config", async () => {
    const fetchMock = stubFetch([]);
    await listAdminConfig();
    expect(fetchMock).toHaveBeenCalledWith("/admin/config", expect.anything());
  });

  it("updateAdminConfig PUTs {value, note}", async () => {
    const fetchMock = stubFetch({});
    await updateAdminConfig("gates.tension_burnin_min", 0.7, "raise the bar");
    expect(fetchMock).toHaveBeenCalledWith(
      "/admin/config/gates.tension_burnin_min",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({ value: 0.7, note: "raise the bar" }),
      }),
    );
  });
});

describe("Users / grant wrappers", () => {
  it("listAdminUsers hits GET /admin/users", async () => {
    const fetchMock = stubFetch([]);
    await listAdminUsers();
    expect(fetchMock).toHaveBeenCalledWith("/admin/users", expect.anything());
  });

  it("setUserAdjudicate POSTs {grant, note}", async () => {
    const fetchMock = stubFetch({});
    await setUserAdjudicate("u-1", true, "onboarding");
    expect(fetchMock).toHaveBeenCalledWith(
      "/admin/users/u-1/adjudicate",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ grant: true, note: "onboarding" }),
      }),
    );
  });
});

describe("Ingest trends + eval dashboard wrappers", () => {
  it("getIngestTrends passes weeks", async () => {
    const fetchMock = stubFetch({});
    await getIngestTrends(8);
    expect(fetchMock).toHaveBeenCalledWith("/admin/ingest/trends?weeks=8", expect.anything());
  });

  it("getIngestTrends omits weeks when absent", async () => {
    const fetchMock = stubFetch({});
    await getIngestTrends();
    expect(fetchMock).toHaveBeenCalledWith("/admin/ingest/trends", expect.anything());
  });

  it("listEvalRuns hits GET /admin/eval/runs", async () => {
    const fetchMock = stubFetch([]);
    await listEvalRuns();
    expect(fetchMock).toHaveBeenCalledWith("/admin/eval/runs", expect.anything());
  });

  it("getEvalRun encodes the run id", async () => {
    const fetchMock = stubFetch({});
    await getEvalRun("run 1");
    expect(fetchMock).toHaveBeenCalledWith("/admin/eval/runs/run%201", expect.anything());
  });
});

describe("Weekly report + burn-in wrappers", () => {
  it("listWeeklyReports hits GET /admin/reports/weekly", async () => {
    const fetchMock = stubFetch([]);
    await listWeeklyReports();
    expect(fetchMock).toHaveBeenCalledWith("/admin/reports/weekly", expect.anything());
  });

  it("getWeeklyReport hits GET /admin/reports/weekly/{id}", async () => {
    const fetchMock = stubFetch({});
    await getWeeklyReport("r-1");
    expect(fetchMock).toHaveBeenCalledWith("/admin/reports/weekly/r-1", expect.anything());
  });

  it("generateWeeklyReport POSTs /admin/reports/weekly/generate", async () => {
    const fetchMock = stubFetch({});
    await generateWeeklyReport();
    expect(fetchMock).toHaveBeenCalledWith(
      "/admin/reports/weekly/generate",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("getBurninStatus hits GET /admin/burnin", async () => {
    const fetchMock = stubFetch({});
    await getBurninStatus();
    expect(fetchMock).toHaveBeenCalledWith("/admin/burnin", expect.anything());
  });

  it("promoteBurnin POSTs {note}", async () => {
    const fetchMock = stubFetch({});
    await promoteBurnin("burn-in cleared");
    expect(fetchMock).toHaveBeenCalledWith(
      "/admin/burnin/promote",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ note: "burn-in cleared" }),
      }),
    );
  });
});

// ---------------------------------------------------------------------------
// Reconciled Phase-B shapes: each admin wrapper is exercised against a mock of
// the REAL backend response (not A1b's assumed shape).
// ---------------------------------------------------------------------------
describe("reconciled real backend shapes", () => {
  it("getIngestTrends resolves the real structure (gates latest-state, weekly docs, queue_depth object)", async () => {
    const real: IngestTrends = {
      weeks: 12,
      window_start: "2026-04-20T00:00:00+00:00",
      gates: [
        {
          source_type: "textbook",
          language: "en",
          stage: "extract",
          metric: "f1",
          measured: 0.91,
          threshold: 0.85,
          passing: true,
          marginal: false,
          trust: "T1-transferred",
          eval_run_id: "run-1",
          updated_at: "2026-07-10T00:00:00+00:00",
        },
        // measured/threshold/eval_run_id/updated_at are nullable server-side;
        // `marginal` and `trust` are NOT NULL columns (migration 0041).
        {
          source_type: "email",
          language: "ru",
          stage: "resolve",
          metric: "false_merge_rate",
          measured: null,
          threshold: null,
          passing: false,
          marginal: false,
          trust: "T1-transferred",
          eval_run_id: null,
          updated_at: null,
        },
      ],
      docs_processed: [{ week: "2026-07-06", source_type: "textbook", language: "en", count: 5 }],
      queue_depth: {
        jobs: [{ stage: "extract", status: "queued", count: 3 }],
        review_items: [{ kind: "entity_merge", status: "open", count: 2 }],
      },
    };
    stubFetch(real);
    const result = await getIngestTrends(12);
    expect(result.gates).toHaveLength(2);
    expect(result.gates[1].measured).toBeNull();
    expect(result.docs_processed[0].week).toBe("2026-07-06");
    expect(result.queue_depth.jobs[0].count).toBe(3);
    expect(result.queue_depth.review_items[0].kind).toBe("entity_merge");
  });

  it("listWeeklyReports unwraps the backend `{reports:[...]}` envelope", async () => {
    const fetchMock = stubFetch({
      reports: [
        {
          report_id: "r-1",
          report_type: "weekly",
          period_start: "2026-07-06T00:00:00+00:00",
          period_end: "2026-07-13T00:00:00+00:00",
          generator_version: "km-weekly/1.0",
          generated_by: null,
          created_at: "2026-07-13T00:00:00+00:00",
        },
      ],
    });
    const result = await listWeeklyReports();
    expect(fetchMock).toHaveBeenCalledWith("/admin/reports/weekly", expect.anything());
    expect(Array.isArray(result)).toBe(true);
    expect(result).toHaveLength(1);
    expect(result[0].report_id).toBe("r-1");
    expect(result[0].report_type).toBe("weekly");
  });

  it("getWeeklyReport resolves the nested `payload` body (not flattened)", async () => {
    const real: WeeklyReportPayload = {
      report_id: "r-1",
      report_type: "weekly",
      period_start: "2026-07-06T00:00:00+00:00",
      period_end: "2026-07-13T00:00:00+00:00",
      generator_version: "km-weekly/1.0",
      generated_by: "admin-1",
      created_at: "2026-07-13T00:00:00+00:00",
      payload: {
        docs_processed: { total: 5, by_status: { indexed: 5 } },
        gate_pass_rates: {
          total: 2,
          passing: 1,
          pass_rate: 0.5,
          strata: [
            {
              source_type: "textbook",
              language: "en",
              stage: "extract",
              metric: "f1",
              measured: 0.91,
              threshold: 0.85,
              passing: true,
            },
          ],
        },
        queue_depths: { jobs: { queued: 3 }, review_items: { open: 2 } },
        tension_precision: {
          precision: 0.8,
          sample_size: 10,
          window: {
            weeks: 8,
            min_adjudications: 20,
            basis: "adjudications",
            size: 10,
            start: "2026-05-01T00:00:00+00:00",
          },
          threshold: 0.75,
          promotable: true,
        },
      },
    };
    stubFetch(real);
    const result = await getWeeklyReport("r-1");
    expect(result.payload.docs_processed.total).toBe(5);
    expect(result.payload.tension_precision.window.basis).toBe("adjudications");
    expect(result.payload.gate_pass_rates.pass_rate).toBe(0.5);
  });

  it("getBurninStatus resolves nullable precision + window OBJECT + candidates", async () => {
    const real: BurninStatus = {
      precision: null, // empty sample -> undefined, not 0.0
      sample_size: 0,
      window: {
        weeks: 8,
        min_adjudications: 20,
        basis: "weeks",
        size: 0,
        start: null,
      },
      threshold: 0.75,
      promotable: false,
      candidates: [{ tension_id: "t-1", ttype: "hard", impact: 9 }],
    };
    stubFetch(real);
    const result = await getBurninStatus();
    expect(result.precision).toBeNull();
    expect(typeof result.window).toBe("object");
    expect(result.window.basis).toBe("weeks");
    expect(result.window.start).toBeNull();
    expect(result.candidates[0].tension_id).toBe("t-1");
  });

  it("promoteBurnin resolves {promoted, count, precision, sample_size}", async () => {
    const real: BurninPromoteResult = {
      promoted: ["t-1", "t-2"],
      count: 2,
      precision: 0.9,
      sample_size: 20,
    };
    stubFetch(real);
    const result = await promoteBurnin();
    expect(result.promoted).toEqual(["t-1", "t-2"]);
    expect(result.count).toBe(2);
    expect(result.sample_size).toBe(20);
  });

  it("setUserAdjudicate resolves the FULL updated user row", async () => {
    stubFetch({ user_id: "u-1", display: "Ada", role: "user", can_adjudicate: true });
    const result = await setUserAdjudicate("u-1", true);
    expect(result).toEqual({
      user_id: "u-1",
      display: "Ada",
      role: "user",
      can_adjudicate: true,
    });
  });

  it("getEvalRun resolves the suite shape (keyed by `suite`, pinned gold_manifest.content_hash)", async () => {
    const real: EvalReport = {
      run_id: "run-1",
      created_at: "2026-07-13T00:00:00+00:00",
      harness_version: "km-eval/1.2.0",
      config_hash: "abc123",
      suites: [
        {
          suite: "extraction",
          gold_manifest: { content_hash: "deadbeef", suite: "extraction" },
          adapter: { name: "live" },
          scores: { f1: 0.9 },
          gates: [
            {
              gate: "extraction_f1_min",
              metric: "f1",
              threshold: 0.85,
              measured: 0.9,
              passing: true,
              stratum: null,
            },
          ],
        },
      ],
    };
    stubFetch(real);
    const result = await getEvalRun("run-1");
    expect(result.suites[0].suite).toBe("extraction");
    expect(result.suites[0].gold_manifest.content_hash).toBe("deadbeef");
    expect(result.suites[0].gates[0].passing).toBe(true);
  });
});
