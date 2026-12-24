// Fable UI review fixes on shared components: M1 (negative bars), M5 (judge drift), m1 (synthetic trust),
// m2 (noise floor / MDD formatting), B1 (RUN-ANYWAY rendering), m6 (not-scored-yet tone).
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { REGISTRY } from "../api/mock/data";
import type { CanaryResult, SuiteResult } from "../api/types";
import { fmtMagnitude } from "../lib/format";
import { renderAt } from "../test/utils";
import { DeviationList, isNotScoredYet } from "../views/Results";
import { BarChart, DeltaGauge } from "./charts";
import { HeadlineCard, JudgeBanner, JudgeDriftBanner, TrustBadge } from "./results";

afterEach(cleanup);

const num = (el: Element, a: string) => parseFloat(el.getAttribute(a)!);

describe("BarChart (M1)", () => {
  it("draws a negative bar downwards from the zero line", () => {
    const { container } = render(
      <BarChart
        ariaLabel="u"
        fmt="utility"
        groups={[
          { key: "a", label: "A", bars: [{ key: "a", label: "A", value: 0.5, colorVar: "--run-a" }] },
          { key: "b", label: "B", bars: [{ key: "b", label: "B", value: -2, lo: -3, hi: -1, colorVar: "--run-b" }] },
        ]}
      />,
    );
    const [pos, neg] = [...container.querySelectorAll("rect.bar")];
    expect(num(neg, "height")).toBeGreaterThan(10);
    // both bars meet at the zero line: the positive bar ends where the negative one starts
    expect(num(neg, "y")).toBeCloseTo(num(pos, "y") + num(pos, "height"), 6);
  });

  it("tops the axis at zero when every value is negative", () => {
    const { container } = render(
      <BarChart
        ariaLabel="u"
        fmt="utility"
        groups={[{ key: "a", label: "A", bars: [{ key: "a", label: "A", value: -1.5, lo: -2, hi: -1, colorVar: "--run-a" }] }]}
      />,
    );
    const ticks = [...container.querySelectorAll(".chart-yaxis span")].map((s) => s.textContent);
    expect(ticks).toContain("0.00");
    expect(ticks).not.toContain("+0.00");
    const [bar] = [...container.querySelectorAll("rect.bar")];
    expect(num(bar, "height")).toBeGreaterThan(10);
  });
});

describe("noise floor and MDD formatting (m2)", () => {
  it("formats magnitudes as the verdict sentence does", () => {
    expect(fmtMagnitude("score100", 1.8734)).toBe("1.9");
    expect(fmtMagnitude("pct", 0.0213)).toBe("2.1 pts");
    expect(fmtMagnitude("utility", 0.123)).toBe("0.12");
    expect(fmtMagnitude("score100", null)).toBe("–");
  });

  it("prints the gauge key and the headline facts formatted, never the raw float", () => {
    render(<DeltaGauge delta={3} lo={1} hi={5} noiseFloor={1.8734} mdd={5.4987} fmt="score100" verdict="better" letter="B" refLetter="A" />);
    expect(screen.getByText(/Noise floor ±1.9$/)).toBeTruthy();
    expect(screen.getByText(/Smallest detectable difference ±5.5$/)).toBeTruthy();
    cleanup();
    const res: SuiteResult = {
      headline: { value: 70, ci_lo: 68, ci_hi: 72, noise_floor: 1.8734, mdd: 5.4987 },
      disqualifiers: [],
      metrics: {},
      issues: [],
      trust: {},
      deviations: [],
    };
    renderAt(<HeadlineCard suite="generate" res={res} />);
    expect(screen.getByText("1.9")).toBeTruthy();
    expect(screen.getByText("5.5")).toBeTruthy();
    expect(screen.queryByText("1.8734")).toBeNull();
    expect(screen.queryByText(/provisional/)).toBeNull();
  });

  it("marks a carried noise floor as provisional on the headline card and the gauge", () => {
    const res: SuiteResult = {
      headline: { value: 70, ci_lo: 68, ci_hi: 72, noise_floor: 1.8734, noise_floor_provisional: true },
      disqualifiers: [],
      metrics: {},
      issues: [],
      trust: {},
      deviations: [],
    };
    renderAt(<HeadlineCard suite="generate" res={res} />);
    expect(screen.getByText("1.9 (provisional)")).toBeTruthy();
    cleanup();
    render(<DeltaGauge delta={3} lo={1} hi={5} noiseFloor={1.8734} provisional mdd={null} fmt="score100" verdict="better" letter="B" refLetter="A" />);
    expect(screen.getByText(/Noise floor ±1.9 \(provisional\)/)).toBeTruthy();
  });
});

describe("JudgeDriftBanner (M5)", () => {
  it("warns when other served models answered as the judge, and is silent otherwise", () => {
    const def = REGISTRY.suites.generate;
    const { container } = render(<JudgeDriftBanner n={0} def={def} />);
    expect(container.textContent).toBe("");
    render(<JudgeDriftBanner n={2} def={def} />);
    expect(screen.getByText(/The judge model changed during scoring for km-generate/)).toBeTruthy();
    expect(screen.getByText(/2 other served models answered/)).toBeTruthy();
    expect(screen.getByText(/Re-score this run before comparing/)).toBeTruthy();
  });
});

describe("JudgeBanner and judged units (v1.6)", () => {
  const def = REGISTRY.suites.generate;
  const base: CanaryResult = { acc: 1, lo: 0.86, hi: 1, n: 23, reliable: false };

  it("says how many canaries are unanswered, and is silent for a reliable judge", () => {
    const { container } = render(<JudgeBanner canary={{ ...base, reliable: true, unanswered: 1, asked: 24 }} def={def} />);
    expect(container.textContent).toBe("");
    render(<JudgeBanner canary={{ ...base, unanswered: 17, asked: 40, short_kinds: ["FAB"] }} def={def} />);
    expect(screen.getByText(/17 of 40 canaries unanswered/)).toBeTruthy();
    expect(screen.getByText(/Mostly unanswered: FAB/)).toBeTruthy();
  });

  it("does not mention a count an older scoring does not have", () => {
    const { container } = render(<JudgeBanner canary={{ ...base, unanswered: null, asked: null, short_kinds: [] }} def={def} />);
    expect(container.textContent).toMatch(/failed its canary check/);
    expect(container.textContent).not.toMatch(/unanswered/i);
  });

  it("shows judged X of Y units on the headline card of a judged suite only", () => {
    const res: SuiteResult = {
      headline: { value: 70, ci_lo: 68, ci_hi: 72 },
      disqualifiers: [],
      metrics: {},
      issues: [],
      trust: {},
      deviations: [],
      units: { all: { judged: 85, total: 90 } },
    };
    renderAt(<HeadlineCard suite="generate" res={res} />);
    expect(screen.getByText(/judged 85 of 90 units/)).toBeTruthy();
    cleanup();
    renderAt(<HeadlineCard suite="adjudication" res={{ ...res, units: null }} />);
    expect(screen.queryByText(/Units judged/)).toBeNull();
  });
});

describe("TrustBadge (m1)", () => {
  it("labels synthetic items and gives every tier its own class", () => {
    render(<TrustBadge trust="synthetic" />);
    const el = screen.getByText("Synthetic items");
    expect(el.className).toContain("trust-synthetic");
  });
});

describe("DeviationList RUN-ANYWAY (B1)", () => {
  it("renders an untitled RUN-ANYWAY row in words, never 'undefined' or a bare dot", () => {
    renderAt(<DeviationList items={[{ id: "RUN-ANYWAY", suite: "extract" } as never]} />);
    expect(screen.getByText("Ran km-extract although the preflight blocked it.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("undefined");
  });

  it("renders the server's title and reason", () => {
    renderAt(
      <DeviationList
        items={[{ id: "RUN-ANYWAY", suite: "extract", title: "Ran km-extract although the preflight blocked it", reason: "The user chose to." }]}
      />,
    );
    expect(screen.getByText("Ran km-extract although the preflight blocked it.")).toBeTruthy();
    expect(screen.getByText(/The user chose to\./)).toBeTruthy();
  });
});

describe("isNotScoredYet (m6)", () => {
  it("matches the server's and the mock's wording", () => {
    expect(isNotScoredYet("run abc has no current scoring")).toBe(true);
    expect(isNotScoredYet("This run has no finished scoring yet.")).toBe(true);
    expect(isNotScoredYet("no run abc")).toBe(false);
  });
});
