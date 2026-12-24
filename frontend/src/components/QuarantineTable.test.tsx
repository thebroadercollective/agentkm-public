import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { QuarantineDoc } from "../api/types";
import { QuarantineTable } from "./QuarantineTable";

afterEach(cleanup);

/** A doc-level quarantine (the original Wave-3b case). */
const QUARANTINED: QuarantineDoc = {
  doc_id: "d-q",
  filename: "broken.pdf",
  status: "quarantined",
  quarantine_code: "checksum_mismatch",
  quarantined_at: "2026-07-09T10:00:00Z",
  extract_gate: null,
  flagged_at: null,
  regions: [],
  chunk_count: 0,
};

/**
 * OI-67: an extract-gate-flagged doc. `status='active'`, `quarantine_code=null`,
 * claims KEPT — the majority case in the live corpus, and the one the table used
 * to render as a bare em-dash with a Re-run button whose semantics are wrong.
 */
const FLAGGED: QuarantineDoc = {
  doc_id: "d-f",
  filename: "flagged.pdf",
  status: "active",
  quarantine_code: null,
  quarantined_at: null,
  extract_gate: {
    code: "CITATION_FAIL",
    citation_fail_rate: 0.83,
    grounding_failures: 12,
    raw_claims: 34,
    threshold: 0.3,
  },
  flagged_at: "2026-07-20T08:00:00Z",
  regions: [],
  chunk_count: 21,
};

describe("QuarantineTable region drill-down", () => {
  it("renders null-paged regions as whole-document / '?' instead of blanks (T9-DA-4)", () => {
    const docs: QuarantineDoc[] = [
      {
        ...QUARANTINED,
        doc_id: "d-null",
        filename: "wholedoc.pdf",
        regions: [
          { page_start: null, page_end: null, reason: "checksum mismatch" },
          { page_start: null, page_end: 4, reason: "front matter garbled" },
        ],
      },
    ];
    render(<QuarantineTable docs={docs} onRerun={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /2 regions/ }));
    expect(screen.getByText(/whole document: checksum mismatch/)).toBeTruthy();
    expect(screen.getByText(/pages \?–4: front matter garbled/)).toBeTruthy();
    // never the bare "pages –" rendering React gives null
    expect(screen.queryByText(/pages –/)).toBeNull();
  });

  it("distinguishes a degraded region from a quarantined one (OI-143 region_status)", () => {
    const docs: QuarantineDoc[] = [
      {
        ...QUARANTINED,
        doc_id: "d-mixed",
        status: "active",
        quarantine_code: null,
        regions: [
          { page_start: 2, page_end: 3, reason: "OCR_NO_TEXT", region_status: "degraded" },
          { page_start: 9, page_end: 9, reason: "unreadable", region_status: "quarantined" },
        ],
      },
    ];
    render(<QuarantineTable docs={docs} onRerun={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: /2 regions/ }));
    expect(screen.getByText(/pages 2–3: OCR_NO_TEXT \(degraded — kept\)/)).toBeTruthy();
    expect(screen.getByText(/pages 9–9: unreadable \(quarantined — lost\)/)).toBeTruthy();
  });
});

describe("QuarantineTable extract-gate flags (OI-67)", () => {
  it("renders the gate code and its measured detail instead of a bare em-dash", () => {
    render(<QuarantineTable docs={[FLAGGED]} onRerun={vi.fn()} />);
    expect(screen.getByText("CITATION_FAIL")).toBeTruthy();
    // The measured rate and the threshold it was judged against (OI-99).
    expect(screen.getByText(/83.0%/)).toBeTruthy();
    expect(screen.getByText(/threshold 30.0%/)).toBeTruthy();
    expect(screen.getByText(/12 of 34/)).toBeTruthy();
  });

  it("says the threshold was not recorded on a pre-OI-99 payload", () => {
    const old: QuarantineDoc = {
      ...FLAGGED,
      doc_id: "d-old",
      extract_gate: { code: "CITATION_FAIL", citation_fail_rate: 0.5 },
    };
    render(<QuarantineTable docs={[old]} onRerun={vi.fn()} />);
    expect(screen.getByText(/threshold not recorded/)).toBeTruthy();
  });

  it("offers a flagged filter that selects extract-gate rows only", () => {
    render(<QuarantineTable docs={[QUARANTINED, FLAGGED]} onRerun={vi.fn()} />);
    expect(screen.getByText("broken.pdf")).toBeTruthy();
    expect(screen.getByText("flagged.pdf")).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/Status/), { target: { value: "flagged" } });
    expect(screen.queryByText("broken.pdf")).toBeNull();
    expect(screen.getByText("flagged.pdf")).toBeTruthy();

    fireEvent.change(screen.getByLabelText(/Status/), { target: { value: "quarantined" } });
    expect(screen.getByText("broken.pdf")).toBeTruthy();
    expect(screen.queryByText("flagged.pdf")).toBeNull();
  });

  it("disables Re-run on a flag-only row — identify is not the remedy for a soft gate", () => {
    const onRerun = vi.fn();
    render(<QuarantineTable docs={[FLAGGED]} onRerun={onRerun} />);
    const btn = screen.getByRole("button", { name: /Re-run/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(btn.title).toMatch(/never quarantined/i);
    fireEvent.click(btn);
    expect(onRerun).not.toHaveBeenCalled();
  });

  it("keeps Re-run enabled on a genuinely quarantined doc", () => {
    const onRerun = vi.fn();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(<QuarantineTable docs={[QUARANTINED]} onRerun={onRerun} />);
    const btn = screen.getByRole("button", { name: /Re-run/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    expect(onRerun).toHaveBeenCalledWith("d-q");
    vi.restoreAllMocks();
  });

  it("keeps Re-run enabled on a region-scoped quarantine of an active doc", () => {
    const regionScoped: QuarantineDoc = {
      ...FLAGGED,
      doc_id: "d-r",
      filename: "textbook.pdf",
      extract_gate: null,
      flagged_at: null,
      regions: [
        { page_start: 10, page_end: 12, reason: "unreadable", region_status: "quarantined" },
      ],
    };
    render(<QuarantineTable docs={[regionScoped]} onRerun={vi.fn()} />);
    expect((screen.getByRole("button", { name: /Re-run/ }) as HTMLButtonElement).disabled).toBe(
      false,
    );
  });

  it("shows an em-dash only when there is genuinely neither a code nor a gate", () => {
    const bare: QuarantineDoc = {
      ...FLAGGED,
      doc_id: "d-bare",
      filename: "bare.pdf",
      extract_gate: null,
      flagged_at: null,
      regions: [{ page_start: 1, page_end: 1, reason: "x", region_status: "degraded" }],
    };
    render(<QuarantineTable docs={[bare]} onRerun={vi.fn()} />);
    expect(screen.getAllByText("—").length).toBeGreaterThan(0);
  });
});
