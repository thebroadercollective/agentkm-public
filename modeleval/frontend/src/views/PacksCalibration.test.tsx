// UI review m9: pack calibration renders as numbers / a per-language table / prose, never a JSON blob.
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { CalValue, perLanguage } from "./Packs";

afterEach(cleanup);

describe("pack calibration", () => {
  it("reads per-language maps of numbers or {value, lo, hi}", () => {
    expect(perLanguage({ en: 1.2, ru: { value: 2.5, lo: 2, hi: 3 }, all: 1.9 })).toEqual({ en: 1.2, ru: 2.5, all: 1.9 });
    expect(perLanguage({ "X-TRUNC": { count: 3 } })).toBeNull();
    expect(perLanguage(3)).toBeNull();
  });

  it("renders a per-language noise floor as an EN/RU/ZH/Overall table in headline units", () => {
    render(
      <dl>
        <CalValue k="noise_floor" v={{ en: 1.8734, ru: { value: 2.04, lo: 1.5, hi: 2.6 }, zh: 3, all: 1.9 }} fmt="score100" />
      </dl>,
    );
    const table = document.querySelector("table.cal-table")!;
    expect([...table.querySelectorAll("th")].map((t) => t.textContent)).toEqual(["EN", "RU", "ZH", "Overall"]);
    expect([...table.querySelectorAll("td")].map((t) => t.textContent)).toEqual(["1.9", "2.0", "3.0", "1.9"]);
    expect(document.body.textContent).not.toContain("{");
  });

  it("shows a note as prose and a plain number formatted", () => {
    render(
      <dl>
        <CalValue k="mdd_note" v="MDD measured on 3 replicate runs." fmt="pct" />
        <CalValue k="mdd" v={0.0213} fmt="pct" />
      </dl>,
    );
    expect(screen.getByText("MDD measured on 3 replicate runs.").className).toContain("cal-note");
    expect(screen.getByText("2.1 pts")).toBeTruthy();
  });
});
