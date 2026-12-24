import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { HealthAlert, HealthCheck, HealthSnapshotResponse } from "../../api/types";
import { Health } from "./Health";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, getHealth: vi.fn() };
});
import { getHealth } from "../../api/client";

const healthMock = vi.mocked(getHealth);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function check(over: Partial<HealthCheck> = {}): HealthCheck {
  return {
    check_id: "jobs.failed",
    plane: "ingestion",
    status: "OK",
    measured: { failed: 0 },
    evidence: "SELECT count(*) FROM km.jobs WHERE state='failed'",
    undo_hint: "",
    ...over,
  };
}

function alert(over: Partial<HealthAlert> = {}): HealthAlert {
  return {
    check_id: "ingest.outlier",
    kind: "document_outlier",
    first_seen: "2026-08-30T09:00:00Z",
    last_seen: "2026-08-30T10:00:00Z",
    detail: { doc_id: "d-1", axes: ["claims_per_chunk", "advisory_share"] },
    levers: [
      {
        id: "quarantine_doc",
        title: "Quarantine the document",
        command: "km quarantine doc --doc-id d-1",
        undo: "km quarantine release --doc-id d-1",
      },
    ],
    ...over,
  };
}

const SNAPSHOT: HealthSnapshotResponse = {
  snapshot_ts: "2026-08-30T10:00:00Z",
  checks: [
    check(),
    check({ check_id: "jobs.stuck", status: "FAIL", undo_hint: "worker_restart" }),
    check({ check_id: "embed.canary", plane: "serving", status: "UNKNOWN" }),
  ],
  alerts_open: [alert()],
};

describe("Health tab", () => {
  it("renders the snapshot timestamp and a plane-grouped check table with statuses", async () => {
    healthMock.mockResolvedValue(SNAPSHOT);
    render(<Health />);

    await screen.findByTestId("snapshot-ts");
    expect(screen.getByTestId("snapshot-ts").textContent).toContain("2026-08-30T10:00:00Z");

    const ingestion = screen.getByTestId("plane-ingestion");
    expect(within(ingestion).getByText("jobs.failed")).toBeTruthy();
    expect(within(ingestion).getByText("jobs.stuck")).toBeTruthy();
    // Worst first inside the plane.
    expect(ingestion.getAttribute("data-worst")).toBe("FAIL");
    expect(within(ingestion).getByText("FAIL")).toBeTruthy();

    const serving = screen.getByTestId("plane-serving");
    // UNKNOWN is rendered as UNKNOWN — never silently as OK.
    expect(within(serving).getByText("UNKNOWN")).toBeTruthy();
  });

  it("renders each alert's what/evidence/levers as copy-paste commands, never action buttons", async () => {
    healthMock.mockResolvedValue(SNAPSHOT);
    render(<Health />);

    const a = await screen.findByTestId("alert-ingest.outlier");
    expect(within(a).getByText("document_outlier")).toBeTruthy();
    expect(within(a).getByText(/What happened:/)).toBeTruthy();
    expect(within(a).getByText(/claims_per_chunk/)).toBeTruthy();
    expect(within(a).getByText("Quarantine the document")).toBeTruthy();
    expect(within(a).getByTestId("copy-command").textContent).toBe(
      "km quarantine doc --doc-id d-1",
    );
    // Every button inside the alert is a Copy button: nothing here acts.
    for (const b of within(a).getAllByRole("button")) {
      expect(b.getAttribute("aria-label")).toMatch(/^Copy command: /);
    }
  });

  it("shows a no-snapshot empty state with the command that creates one", async () => {
    healthMock.mockResolvedValue({ snapshot_ts: null, checks: [], alerts_open: [] });
    render(<Health />);

    const empty = await screen.findByTestId("no-snapshot");
    expect(within(empty).getByText("No snapshot yet")).toBeTruthy();
    const commands = screen.getAllByTestId("copy-command").map((n) => n.textContent);
    expect(commands).toContain("km health");
  });

  it("pairs the one-strike detector and rule 1c as two labeled questions", async () => {
    healthMock.mockResolvedValue({
      snapshot_ts: "2026-08-30T10:00:00Z",
      checks: [
        check({
          check_id: "adjudication.rule_1c",
          plane: "adjudication",
          status: "OK",
          measured: { n: 153, fm: 0, wilson_upper: 0.0245 },
          evidence: "rule 1c sitting, campaign relight-2026-08-23",
        }),
      ],
      alerts_open: [
        alert({
          check_id: "adjudication.one_strike",
          kind: "one_strike_false_merge",
          detail: { pair: "e-1/e-2" },
          levers: [
            {
              id: "revert_campaign",
              title: "Revert the campaign",
              command: "km adjudicate revert relight-2026-08-23",
              undo: "",
            },
          ],
        }),
      ],
    });
    render(<Health />);

    const pair = await screen.findByTestId("two-questions");
    const detector = within(pair).getByTestId("question-detector");
    const rule = within(pair).getByTestId("question-rule1c");

    expect(within(detector).getByText("Did the expensive error happen at all?")).toBeTruthy();
    expect(within(rule).getByText("Is the rate inside the bound?")).toBeTruthy();

    // Both answers stand: the detector's YES and rule 1c's PASS, neither annotated
    // as overriding the other.
    expect(within(detector).getByText(/YES/)).toBeTruthy();
    expect(within(rule).getByText(/PASS/)).toBeTruthy();
    expect(pair.textContent).not.toMatch(/overrid|contradict/i);

    // The detector alert is rendered ONCE (inside the pair), not repeated below.
    expect(screen.getAllByTestId("alert-adjudication.one_strike")).toHaveLength(1);
    expect(screen.getByTestId("no-alerts")).toBeTruthy();
  });

  it("does not pair when only one instrument is present", async () => {
    healthMock.mockResolvedValue({
      snapshot_ts: "2026-08-30T10:00:00Z",
      checks: [check({ check_id: "adjudication.rule_1c", plane: "adjudication", status: "OK" })],
      alerts_open: [],
    });
    render(<Health />);
    await screen.findByTestId("plane-adjudication");
    expect(screen.queryByTestId("two-questions")).toBeNull();
  });

  it("self-gates a 403 instead of going dark", async () => {
    healthMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Health />);
    await screen.findByText("Admin role required");
  });

  it("shows a transient failure inline", async () => {
    healthMock.mockRejectedValue(new Error("boom"));
    render(<Health />);
    await waitFor(() => expect(screen.getByText("boom")).toBeTruthy());
  });
});
