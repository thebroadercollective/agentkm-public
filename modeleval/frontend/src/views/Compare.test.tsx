import { cleanup, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { setTransport } from "../api/client";
import { createMockServer } from "../api/mock/server";
import type { Compare as CompareT, CompareCell, Verdict } from "../api/types";
import { bestRuns } from "../lib/compare";
import { renderAt } from "../test/utils";
import { ComparePage, refusalAdvice, VerdictCard } from "./Compare";

afterEach(() => {
  cleanup();
  setTransport(null);
});

const cell = (run: string, value: number | null): CompareCell => ({ run, value, ci_lo: null, ci_hi: null, best: false, sig_vs_ref: false });

describe("bestRuns (direction-aware)", () => {
  it("marks the highest when higher is better", () => {
    expect(bestRuns([cell("a", 0.8), cell("b", 0.9), cell("c", 0.7)], "higher")).toEqual(["b"]);
  });
  it("marks the lowest when lower is better", () => {
    expect(bestRuns([cell("a", 0.08), cell("b", 0.02), cell("c", 0.05)], "lower")).toEqual(["b"]);
  });
  it("marks nobody on an all-way tie or a tie for best", () => {
    expect(bestRuns([cell("a", 3), cell("b", 3)], "lower")).toEqual([]);
    expect(bestRuns([cell("a", 1), cell("b", 1), cell("c", 2)], "lower")).toEqual([]);
  });
  it("ignores missing values", () => {
    expect(bestRuns([cell("a", null), cell("b", 0.5), cell("c", 0.4)], "higher")).toEqual(["b"]);
    expect(bestRuns([cell("a", null), cell("b", 0.5)], "higher")).toEqual([]);
  });
});

const V = (verdict: Verdict["verdict"], sentence: string): Verdict => ({
  run: "r2",
  vs: "r1",
  verdict,
  delta: 7.4,
  ci_lo: 3.1,
  ci_hi: 11.8,
  noise_floor: 2,
  mdd: 5.5,
  sentence,
});

describe("VerdictCard", () => {
  const letters = { r1: "A", r2: "B" } as const;
  it.each([
    ["better", "Better"],
    ["worse", "Worse"],
    ["no_difference", "No difference detected"],
    ["disqualified", "Disqualified"],
  ] as const)("renders %s with the server sentence and a word, not colour alone", (kind, word) => {
    const sentence = `Server sentence for ${kind}.`;
    renderAt(<VerdictCard suite="generate" v={V(kind, sentence)} letters={{ ...letters }} />);
    const card = screen.getByTestId("verdict-generate-r2");
    expect(card.className).toContain(`verdict-${kind}`);
    expect(within(card).getByText(sentence)).toBeTruthy();
    expect(within(card).getByText(word)).toBeTruthy();
    expect(card.querySelector(".verdict-badge svg")).not.toBeNull();
    // The gauge is drawn for measurable verdicts only.
    expect(card.querySelector("figure.gauge") !== null).toBe(kind !== "disqualified");
    if (kind === "no_difference") expect(within(card).getByText(/could have detected a difference of 5.5/)).toBeTruthy();
  });

  it("shows the per-language verdicts in the card, word + delta + interval (M6)", () => {
    const v: Verdict = {
      ...V("better", "Overall."),
      by_language: {
        en: { verdict: "better", delta: 9.1, ci_lo: 2, ci_hi: 15, noise_floor: 2, mdd: 6, sentence: "EN sentence." },
        ru: { verdict: "worse", delta: -4.2, ci_lo: -8, ci_hi: -1, noise_floor: 2, mdd: 6, sentence: "RU sentence." },
      },
    };
    renderAt(<VerdictCard suite="generate" v={v} letters={{ ...letters }} />);
    const en = screen.getByTestId("lang-verdict-en");
    const ru = screen.getByTestId("lang-verdict-ru");
    expect(within(en).getByText("Better")).toBeTruthy();
    expect(en.textContent).toContain("+9.1");
    expect(en.textContent).toContain("[+2.0, +15.0]");
    expect(within(ru).getByText("Worse")).toBeTruthy();
    expect(ru.textContent).toContain("−4.2");
    expect(ru.textContent).toContain("RU sentence.");
    expect(screen.queryByTestId("lang-verdict-zh")).toBeNull();
  });
});

describe("refusal advice (m3)", () => {
  it("picks the advice by reason", () => {
    const corrupt = refusalAdvice(["extract: X is a TEST-ONLY calibration arm (T-CORRUPT), never a candidate"]);
    expect(corrupt.join(" ")).toMatch(/can never be compared/);
    expect(corrupt.join(" ")).not.toMatch(/Re-score/);
    expect(refusalAdvice(["generate: the judge model changed while X was scored (re-score first)"]).join(" ")).toMatch(/Re-score the runs/);
    expect(refusalAdvice(["extract: different pack ids (a, b)"]).join(" ")).toMatch(/fair comparison needs the same pack/);
  });

  it("lists several server reasons one per line", async () => {
    const mock = createMockServer();
    setTransport(async (m, path, body) => {
      const r = await mock(m, path, body);
      if (path.startsWith("/api/compare") && r.status === 200) {
        return { ...r, body: { ...(r.body as object), refused: { reason: "generate: judge unreliable for X; adjudication: different pack ids (a, b)" } } };
      }
      return r;
    });
    renderAt(<ComparePage />, "/compare?runs=r-base1,r-nv4q&ref=r-base1&suite=extract");
    const first = await screen.findByText("generate: judge unreliable for X");
    expect(first.tagName).toBe("LI");
    expect(screen.getByText("adjudication: different pack ids (a, b)").tagName).toBe("LI");
  });
});

describe("ComparePage", () => {
  it("renders verdicts and marks the better cell by registry direction", async () => {
    setTransport(createMockServer());
    renderAt(<ComparePage />, "/compare?runs=r-base1,r-nv4q,r-g27b&ref=r-base1&suite=extract");
    await waitFor(() => expect(screen.getAllByText(/for km-extract/).length).toBeGreaterThan(0));
    // A disqualified verdict states it in words.
    expect(screen.getByText(/disqualified for km-adjudication:/)).toBeTruthy();
    // truncation_rate is "lower is better": the marked cell holds the minimum value.
    const cells = ["A", "B", "C"].map((l) => screen.getByTestId(`cell-truncation_rate-${l}`));
    const vals = cells.map((c) => parseFloat(c.textContent!.replace(/[^\d.]/g, " ").trim().split(/\s+/)[0]));
    const marked = cells.filter((c) => c.dataset.best === "1");
    expect(marked.length).toBe(1);
    expect(vals[cells.indexOf(marked[0])]).toBe(Math.min(...vals));
    // keyfact_recall is "higher is better".
    const hc = ["A", "B", "C"].map((l) => screen.getByTestId(`cell-keyfact_recall-${l}`));
    const hv = hc.map((c) => parseFloat(c.textContent!.replace(/[^\d.]/g, " ").trim().split(/\s+/)[0]));
    const hm = hc.filter((c) => c.dataset.best === "1");
    expect(hm.length).toBe(1);
    expect(hv[hc.indexOf(hm[0])]).toBe(Math.max(...hv));
  });

  it("greys only a tested, non-significant cell; an untested cell is marked, not greyed (M4)", async () => {
    const mock = createMockServer();
    setTransport(async (m, path, body) => {
      const r = await mock(m, path, body);
      if (path.startsWith("/api/compare") && r.status === 200) {
        const c = r.body as CompareT;
        for (const cell of c.suites.extract!.metrics.truncation_rate.all!) {
          if (cell.run === "r-nv4q") cell.sig_vs_ref = null;
          if (cell.run === "r-g27b") cell.sig_vs_ref = false;
        }
      }
      return r;
    });
    renderAt(<ComparePage />, "/compare?runs=r-base1,r-nv4q,r-g27b&ref=r-base1&suite=extract");
    const b = await screen.findByTestId("cell-truncation_rate-B");
    const c = screen.getByTestId("cell-truncation_rate-C");
    expect(b.className).not.toContain("nonsig");
    expect(b.className).toContain("untested");
    expect(b.textContent).toContain("(not tested per item)");
    expect(c.className).toContain("nonsig");
    expect(c.textContent).toContain("(not significant)");
    expect(screen.getAllByText(/not tested item by item/).length).toBeGreaterThan(0);
  });

  it("names the reference options by model and quantisation (m10)", async () => {
    setTransport(createMockServer());
    renderAt(<ComparePage />, "/compare?runs=r-base1,r-nv4q&ref=r-base1&suite=extract");
    const host = await screen.findByRole("radiogroup", { name: "Reference run" });
    expect(host.textContent).toMatch(/A · .+, .+/);
    expect(host.textContent).not.toMatch(/Run A/);
  });

  it("explains a refusal in plain words", async () => {
    setTransport(createMockServer());
    renderAt(<ComparePage />, "/compare?runs=r-base1,r-old1&ref=r-base1");
    await waitFor(() => expect(screen.getByText("kmeval will not compare these runs.")).toBeTruthy());
    expect(screen.getByText(/cannot be compared/)).toBeTruthy();
  });

  it("shows the endpoints that were compared when only some were refused", async () => {
    // FIX1 LXC e2e: generate refused (unreliable judge) must not hide the extract verdict.
    const mock = createMockServer();
    setTransport(async (m, path, body) => {
      const r = await mock(m, path, body);
      if (path.startsWith("/api/compare") && r.status === 200) {
        return { ...r, body: { ...(r.body as object), refused: { reason: "generate: judge unreliable for X" } } };
      }
      return r;
    });
    renderAt(<ComparePage />, "/compare?runs=r-base1,r-nv4q&ref=r-base1&suite=extract");
    await waitFor(() => expect(screen.getByText("Some endpoints were not compared.")).toBeTruthy());
    expect(screen.getByText(/generate: judge unreliable/)).toBeTruthy();
    expect(screen.getAllByText(/for km-extract/).length).toBeGreaterThan(0);
  });
});
