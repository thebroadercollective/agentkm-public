import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Tension, TensionPole } from "../api/types";
import { TensionTable } from "./TensionTable";

afterEach(cleanup);

const TENSIONS: Tension[] = [
  {
    tension_id: "t1",
    ttype: "hard",
    status: "open",
    dismissed_spurious: false,
    visibility: "admin",
    impact: 9.5,
    entity_ids: ["e1", "e2"],
    engine_rationale: "spec vs observation mismatch",
    needs_reeval: true,
    created_at: "2026-07-10T00:00:00Z",
  },
];

const POLES: TensionPole[] = [
  {
    claim_id: "c1",
    quote: "pressure is 10 bar",
    value_raw: "10 bar",
    modality: "specification",
    polarity: "affirms",
    doc_id: "d1",
    doc_title: "spec.pdf",
    authority_tier: 1,
    advisory: false,
  },
];

describe("TensionTable", () => {
  it("renders a tension row with type, impact and rationale", () => {
    render(<TensionTable tensions={TENSIONS} expandedPoles={{}} onToggle={vi.fn()} />);
    expect(screen.getByText(/hard/)).toBeTruthy();
    expect(screen.getByText("9.50")).toBeTruthy();
    expect(screen.getByText(/spec vs observation/)).toBeTruthy();
    expect(screen.getByText(/needs re-eval/)).toBeTruthy();
  });

  it("expand button calls onToggle", () => {
    const onToggle = vi.fn();
    render(<TensionTable tensions={TENSIONS} expandedPoles={{}} onToggle={onToggle} />);
    fireEvent.click(screen.getByRole("button", { name: "▸" }));
    expect(onToggle).toHaveBeenCalledWith("t1");
  });

  it("shows a loading row while poles are undefined", () => {
    render(
      <TensionTable tensions={TENSIONS} expandedPoles={{ t1: undefined }} onToggle={vi.fn()} />,
    );
    expect(screen.getByText(/Loading poles/)).toBeTruthy();
  });

  it("renders poles with quotes and source once loaded (AC-3 surface)", () => {
    render(<TensionTable tensions={TENSIONS} expandedPoles={{ t1: POLES }} onToggle={vi.fn()} />);
    expect(screen.getByText(/pressure is 10 bar/)).toBeTruthy();
    expect(screen.getByText(/spec\.pdf/)).toBeTruthy();
    expect(screen.getByText("specification/affirms")).toBeTruthy();
  });

  it("N2: a negating pole shows its display value, never the bare stored value", () => {
    // s147-n2: the API's value_display is what a person reads; value_raw "supported" is the R1-stripped store value
    const poles: TensionPole[] = [
      {
        ...POLES[0],
        claim_id: "a",
        value_raw: "supported",
        value_display: "supported",
        polarity: "affirms",
      },
      {
        ...POLES[0],
        claim_id: "n",
        value_raw: "supported",
        value_display: "not supported",
        polarity: "negates",
      },
    ];
    render(<TensionTable tensions={TENSIONS} expandedPoles={{ t1: poles }} onToggle={vi.fn()} />);
    const shown = screen.getAllByText(/supported/, { selector: "b" }).map((b) => b.textContent);
    expect(shown).toEqual(["supported", "not supported"]); // known-worse: ["supported", "supported"]
  });

  it("N2: a pole without value_display (an older API) still shows value_raw", () => {
    render(<TensionTable tensions={TENSIONS} expandedPoles={{ t1: POLES }} onToggle={vi.fn()} />);
    expect(screen.getByText("10 bar", { selector: "b" })).toBeTruthy();
  });

  it("empty list shows a placeholder", () => {
    render(<TensionTable tensions={[]} expandedPoles={{}} onToggle={vi.fn()} />);
    expect(screen.getByText(/No tensions match/)).toBeTruthy();
  });

  it("renders a visibility badge and a dismissed badge when dismissed_spurious", () => {
    const dismissed: Tension = { ...TENSIONS[0], dismissed_spurious: true, visibility: "user" };
    render(<TensionTable tensions={[dismissed]} expandedPoles={{}} onToggle={vi.fn()} />);
    expect(screen.getByText("user")).toBeTruthy();
    expect(screen.getByText("dismissed")).toBeTruthy();
  });

  it("renders renderActions inside the expanded row for the open tension", () => {
    const onToggle = vi.fn();
    render(
      <TensionTable
        tensions={TENSIONS}
        expandedPoles={{ t1: POLES }}
        onToggle={onToggle}
        renderActions={(t) => <div>actions-for-{t.tension_id}</div>}
      />,
    );
    expect(screen.getByText("actions-for-t1")).toBeTruthy();
  });

  it("does not render actions for a row that is not expanded", () => {
    render(
      <TensionTable
        tensions={TENSIONS}
        expandedPoles={{}}
        onToggle={vi.fn()}
        renderActions={(t) => <div>actions-for-{t.tension_id}</div>}
      />,
    );
    expect(screen.queryByText("actions-for-t1")).toBeNull();
  });
});
