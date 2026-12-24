// C2 cross-check (review finding 1): the server-written verdict sentence and the UI gauge print the SAME
// numbers for score100. The fixture is produced by the Python end-to-end test
// (modeleval/tests/test_c2_end_to_end.py: real scoring core -> compare route -> sentence).
import { describe, expect, it } from "vitest";

import type { Fmt } from "../api/types";
import fixture from "../test/fixtures/c2-compare.json";
import { spreadPct } from "../views/Compare";
import { fmtCI, fmtDelta, fmtValue } from "./format";

const ascii = (s: string) => s.replace("−", "-");

describe("C2: score100 is 0..100 end to end", () => {
  const fmt = fixture.fmt as Fmt;
  const v = fixture.verdict;

  it("the sentence prints the gauge's delta and CI", () => {
    expect(fmt).toBe("score100");
    expect(v.sentence).toContain(`${ascii(fmtDelta(fmt, v.delta))} ${fmtCI(fmt, v.ci_lo, v.ci_hi)}`);
  });

  it("the sentence prints the gauge's noise floor and MDD", () => {
    expect(v.sentence).toContain(`noise floor ${fmtValue(fmt, v.noise_floor)}`);
    expect(v.sentence).toContain(`MDD ${fmtValue(fmt, v.mdd)}`);
  });

  it("score100 is formatted raw (never x100)", () => {
    expect(fmtValue("score100", 72.4)).toBe("72.4");
    expect(fmtDelta("score100", 7.4)).toBe("+7.4");
  });

  it("the compare spread bar scales score100 spreads out of 100 points", () => {
    expect(spreadPct("score100", 1)).toBe(1);
    expect(spreadPct("score100", 50)).toBe(50);
    expect(spreadPct("pct", 0.25)).toBe(25);
    expect(spreadPct("score100", 400)).toBe(100);
  });
});
