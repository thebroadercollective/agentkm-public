import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { DegradationClassDetail, DegradationsReport } from "../../api/types";
import { Degradations } from "./Degradations";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, getDegradations: vi.fn(), getDegradationClass: vi.fn() };
});
import { getDegradationClass, getDegradations } from "../../api/client";

const listMock = vi.mocked(getDegradations);
const detailMock = vi.mocked(getDegradationClass);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function cls(over: Partial<DegradationsReport["classes"][number]>) {
  return {
    id: "claims.advisory",
    plane: "claims",
    shape: "S" as const,
    title: "Advisory claims",
    tier: "warn" as const,
    posture: "warn" as const,
    probe_ok: true,
    detail: "156,691 / ~282,425",
    value: {},
    oi: "OI-42",
    label: "advisory claims",
    throttled: false,
    persists: "km.claims.advisory + advisory_reason text[]",
    surfaced_by: null,
    covers: [],
    covered_by: null,
    note: "",
    dimpl: null,
    expires: null,
    sign_off_expired: false,
    reversal_triggers: [],
    evidence: null,
    detail_url: "/admin/degradations/claims.advisory",
    ...over,
  };
}

const REPORT: DegradationsReport = {
  window_hours: 24,
  generated_at: "2026-08-07T10:00:00Z",
  counts_are_lower_bounds: true,
  summary: {
    classes: 4,
    fail: 1,
    warn: 1,
    ok: 0,
    unsurfaced: 2,
    probes_failed: 1,
    ledger_writes_lost: 0,
  },
  classes: [
    cls({}),
    cls({
      id: "retrieval.phase_mismatch",
      plane: "retrieval",
      shape: "E",
      title: "/ask served off the ingestion plane",
      tier: "fail",
      posture: "fail",
      detail: "≥2 in 24 h",
      event_summary: {
        n: 2,
        last_ts: "2026-08-07T09:00:00Z",
        worst_severity: "fail",
        dropped_since_last: 0,
      },
    }),
    cls({
      id: "llm.transport_retry",
      plane: "llm",
      shape: "N",
      title: "LiteLLM transport retry",
      posture: "unsurfaced",
      probe_ok: null,
      detail: "",
      persists: "nothing — no counter, no audit row",
    }),
    cls({
      id: "claims.strata_exemption_html_other",
      title: "html/other exempt from the strata-gate fail-safe",
      tier: "accepted",
      posture: "warn",
      detail: "ACCEPTED — 90 days remaining",
      dimpl: "D-IMPL-x",
      expires: "2026-11-05",
      reversal_triggers: ["the expiry passes without html/other gold"],
    }),
  ],
};

describe("Degradations panel", () => {
  it("renders every class in the catalog, including the ones nothing measures", async () => {
    listMock.mockResolvedValue(REPORT);
    render(<Degradations />);
    await waitFor(() => expect(screen.getByText("Advisory claims")).toBeTruthy());
    // The unsurfaced class is SHOWN — filtering it out is how this surface would lie.
    expect(screen.getByText("LiteLLM transport retry")).toBeTruthy();
    expect(screen.getByText("llm.transport_retry")).toBeTruthy();
  });

  it("marks an unsurfaced class as unsurfaced, never as OK", async () => {
    listMock.mockResolvedValue(REPORT);
    const { container } = render(<Degradations />);
    await waitFor(() => expect(screen.getByText("LiteLLM transport retry")).toBeTruthy());
    const row = container.querySelector('[data-posture="unsurfaced"]');
    expect(row).toBeTruthy();
    expect(row!.textContent).toContain("Not surfaced yet");
    expect(row!.textContent).toContain("nothing — no counter");
  });

  it("says out loud that counts are lower bounds", async () => {
    listMock.mockResolvedValue(REPORT);
    render(<Degradations />);
    await waitFor(() => expect(screen.getByText(/lower bounds/)).toBeTruthy());
  });

  it("reports a failed probe as UNKNOWN rather than dropping the class", async () => {
    listMock.mockResolvedValue({
      ...REPORT,
      classes: [cls({ probe_ok: false, detail: "probe FAILED — posture UNKNOWN: timeout" })],
    });
    render(<Degradations />);
    // Two matches by design: the row itself, and the summary line that says a class whose
    // probe failed is reported as UNKNOWN and never OK.
    await waitFor(() => expect(screen.getAllByText(/UNKNOWN/).length).toBeGreaterThan(1));
    expect(screen.getByText(/^UNKNOWN — probe FAILED/)).toBeTruthy();
  });

  it("warns when ledger writes were lost, because the window is then incomplete", async () => {
    listMock.mockResolvedValue({
      ...REPORT,
      summary: { ...REPORT.summary, ledger_writes_lost: 4 },
    });
    render(<Degradations />);
    await waitFor(() => expect(screen.getByText(/4 ledger write\(s\) LOST/)).toBeTruthy());
  });

  it("renders an ACCEPTED class distinctly, with its end condition", async () => {
    listMock.mockResolvedValue(REPORT);
    render(<Degradations />);
    await waitFor(() => expect(screen.getByText("ACCEPTED")).toBeTruthy());
    expect(screen.getByText(/expires 2026-11-05/)).toBeTruthy();
    expect(screen.getByText(/ends when/)).toBeTruthy();
  });

  it("calls a lapsed sign-off expired rather than still accepted", async () => {
    listMock.mockResolvedValue({
      ...REPORT,
      classes: [
        cls({ tier: "accepted", dimpl: "D-IMPL-x", expires: "2026-01-01", sign_off_expired: true }),
      ],
    });
    render(<Degradations />);
    await waitFor(() => expect(screen.getByText("SIGN-OFF EXPIRED")).toBeTruthy());
  });

  it("shows a class's ledger rows when the row is expanded", async () => {
    listMock.mockResolvedValue(REPORT);
    const detail: DegradationClassDetail = {
      ...cls({ id: "retrieval.phase_mismatch", shape: "E" }),
      window_hours: 24,
      events: [
        {
          id: 9,
          ts: "2026-08-07T09:00:00Z",
          class: "retrieval.phase_mismatch",
          plane: "retrieval",
          severity: "fail",
          subject_type: "trace",
          subject_id: "t-1",
          oi: "OI-122",
          detail: { phase: "ingestion" },
          dropped_since_last: 0,
        },
      ],
    };
    detailMock.mockResolvedValue(detail);
    render(<Degradations />);
    await waitFor(() =>
      expect(screen.getByText("/ask served off the ingestion plane")).toBeTruthy(),
    );
    fireEvent.click(screen.getByText("/ask served off the ingestion plane"));
    await waitFor(() => expect(screen.getByText(/"phase":"ingestion"/)).toBeTruthy());
    expect(detailMock).toHaveBeenCalledWith("retrieval.phase_mismatch", 24);
  });

  it("explains that a state-shaped class has no ledger rows by construction", async () => {
    listMock.mockResolvedValue(REPORT);
    detailMock.mockResolvedValue({ ...cls({}), window_hours: 24, events: [] });
    render(<Degradations />);
    await waitFor(() => expect(screen.getByText("Advisory claims")).toBeTruthy());
    fireEvent.click(screen.getByText("Advisory claims"));
    await waitFor(() => expect(screen.getByText(/State-shaped/)).toBeTruthy());
  });

  it("re-queries when the window changes", async () => {
    listMock.mockResolvedValue(REPORT);
    render(<Degradations />);
    await waitFor(() => expect(listMock).toHaveBeenCalledWith(24));
    fireEvent.change(screen.getByLabelText("Window"), { target: { value: "168" } });
    await waitFor(() => expect(listMock).toHaveBeenCalledWith(168));
  });

  it("self-gates a 403 instead of taking the shell down", async () => {
    listMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Degradations />);
    await waitFor(() => expect(screen.getByText("Admin role required")).toBeTruthy());
  });
});
