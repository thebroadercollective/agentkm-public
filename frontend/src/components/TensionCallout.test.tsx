import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { TensionCallout, type TensionCalloutPole } from "./TensionCallout";

afterEach(cleanup);

const POLES: TensionCalloutPole[] = [
  {
    value: "5 MPa",
    source_title: "ГОСТ 12345",
    authority_tier: 1,
    date: "2024-03-01",
    claim_id: "abc123",
  },
  {
    value: "7 MPa",
    source_title: "field report",
    authority_tier: 3,
    date: null,
    claim_id: "def456",
  },
];

describe("TensionCallout", () => {
  it("renders the ⚖ header with the subject", () => {
    render(<TensionCallout subject="pressure rating" poles={POLES} />);
    expect(screen.getByText(/⚖/)).toBeTruthy();
    expect(screen.getByText(/Conflicting sources/)).toBeTruthy();
    expect(screen.getByText(/pressure rating/)).toBeTruthy();
  });

  it("renders each pole with value, source and tier, its marker a source mark (never raw [[claim:]] code)", () => {
    // Session 138 lane L-FIX (review m9): replaces the raw-marker assertion.
    const { container } = render(<TensionCallout subject="pressure rating" poles={POLES} />);
    expect(screen.getByText("5 MPa")).toBeTruthy();
    expect(screen.getByText(/ГОСТ 12345/)).toBeTruthy();
    expect(screen.getByText(/authority tier 1/)).toBeTruthy();
    expect(container.textContent).not.toContain("[[claim:");
    // no handler: inert marks that still carry the claim id
    expect(container.querySelector('[data-claim="abc123"]')?.tagName).toBe("SPAN");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("a pole mark opens the claim's sources when a handler is given", () => {
    const opened: string[] = [];
    render(
      <TensionCallout
        subject="pressure rating"
        poles={POLES}
        onClaimSources={(id) => opened.push(id)}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Sources for this value: field report/ }));
    expect(opened).toEqual(["def456"]);
  });

  it("hide citations hides the pole marks (display only)", () => {
    const { container } = render(
      <TensionCallout subject="s" poles={POLES} onClaimSources={() => {}} hideCitations />,
    );
    expect(container.querySelector("blockquote")?.className).toMatch(/hideMarks/);
    expect(container.querySelectorAll("[data-claim]").length).toBe(2);
  });

  it("a bare pole (no resolved value) still gets its source mark (bare-marker fallback)", () => {
    const { container } = render(
      <TensionCallout subject="pressure rating" poles={[{ claim_id: "xyz789" }]} />,
    );
    expect(container.querySelector('[data-claim="xyz789"]')).toBeTruthy();
    expect(container.textContent).not.toContain("[[claim:");
  });
});
