import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { fixtureTrace } from "./TraceTables.fixture";
import { TraceTables } from "./TraceTables";

/** Session 138 L-I: the sections sit under tabs — open one by clicking its tab, like a user. */
function openTab(label: RegExp) {
  fireEvent.click(screen.getByRole("tab", { name: label }));
}

afterEach(cleanup);

describe("TraceTables", () => {
  it("renders the router section (normalized query, language, path)", () => {
    render(<TraceTables trace={fixtureTrace} />);
    expect(screen.getByText("температура плавления стали")).toBeTruthy();
    expect(screen.getByText(/\bru\b/)).toBeTruthy();
    expect(screen.getByText(/point/)).toBeTruthy();
  });

  it("renders one table per arm with rank, chunk and score", () => {
    render(<TraceTables trace={fixtureTrace} />);
    openTab(/arms/i);
    const denseText = screen.getByRole("table", { name: "dense_text" });
    const rows = within(denseText).getAllByRole("row");
    // header + 2 candidates
    expect(rows).toHaveLength(3);
    expect(within(denseText).getByText("chunk-a")).toBeTruthy();
    expect(within(denseText).getByText("0.7100")).toBeTruthy();
    expect(screen.getByRole("table", { name: "dense_visual" })).toBeTruthy();
    expect(screen.getByRole("table", { name: "fts" })).toBeTruthy();
  });

  it("splits the fused list into selected and below-cutoff sections", () => {
    render(<TraceTables trace={fixtureTrace} />);
    openTab(/fusion/i);
    const selected = screen.getByRole("table", { name: /selected/i });
    const below = screen.getByRole("table", { name: /below cutoff/i });
    expect(within(selected).getByText("chunk-b")).toBeTruthy();
    expect(within(selected).getByText("chunk-a")).toBeTruthy();
    expect(within(selected).queryByText("chunk-c")).toBeNull();
    expect(within(below).getByText("chunk-c")).toBeTruthy();
    expect(within(below).getByText("chunk-v")).toBeTruthy();
    expect(within(below).queryByText("chunk-b")).toBeNull();
  });

  it("shows arm_ranks per fused entry", () => {
    render(<TraceTables trace={fixtureTrace} />);
    openTab(/fusion/i);
    const selected = screen.getByRole("table", { name: /selected/i });
    // chunk-b came from dense_text rank 2 and fts rank 1
    expect(within(selected).getByText("dense_text#2 fts#1")).toBeTruthy();
  });

  it("renders rerank scores with kept markers", () => {
    render(<TraceTables trace={fixtureTrace} />);
    openTab(/rerank/i);
    const rerank = screen.getByRole("table", { name: /rerank/i });
    const bodyRows = within(rerank).getAllByRole("row").slice(1);
    expect(bodyRows).toHaveLength(4);
    expect(within(rerank).getByText("0.9300")).toBeTruthy();
    // kept rows are marked, non-kept are not
    const keptMarks = within(rerank).getAllByText("✓");
    expect(keptMarks).toHaveLength(2);
  });

  it("renders cutoff params, ef_search and timings", () => {
    render(<TraceTables trace={fixtureTrace} />);
    openTab(/parameters/i);
    expect(screen.getByText(/τ = 0.3/)).toBeTruthy();
    expect(screen.getByText(/keep_top = 12/)).toBeTruthy();
    expect(screen.getByText(/kept = 2/)).toBeTruthy();
    expect(screen.getByText(/ef_search = 120/)).toBeTruthy();
    expect(screen.getByText(/rerank: 220.1 ms/)).toBeTruthy();
  });

  // OI-217 lever B (session 35): when the lever is ON the rerank runs against a TRANSLATED
  // query. Nothing else in the trace shows it, and the probe replays with it — so the trace
  // inspector is the lever's verification marker.
  describe("rerank query (OI-217 lever B)", () => {
    const withRerankQuery = (rerank_query: string, rerank_query_language?: string | null) => ({
      ...fixtureTrace,
      stages: { ...fixtureTrace.stages, rerank_query, rerank_query_language },
    });

    it("shows the translated rerank query and its language when it differs", () => {
      render(
        <TraceTables
          trace={withRerankQuery("steel melting temperature", "en")}
          initialTab="params"
        />,
      );
      expect(screen.getByText(/rerank query = steel melting temperature/)).toBeTruthy();
      expect(screen.getByText(/\(en\)/)).toBeTruthy();
    });

    it("stays silent when the rerank ran with the normalized query", () => {
      render(
        <TraceTables
          trace={withRerankQuery(fixtureTrace.router.normalized_query)}
          initialTab="params"
        />,
      );
      expect(screen.queryByText(/rerank query =/)).toBeNull();
    });

    it("says how many passages the translation scored under per_passage_language", () => {
      const trace = {
        ...fixtureTrace,
        stages: {
          ...fixtureTrace.stages,
          rerank_query: "steel melting temperature",
          rerank_query_language: "en",
          rerank_model: {
            query_mode: "per_passage_language",
            passage_query: {
              translated_language: "en",
              n_original: 38,
              n_translated: 12,
              calls: 2,
            },
          },
        },
      };
      render(<TraceTables trace={trace} initialTab="params" />);
      expect(
        screen.getByText(
          /rerank query = steel melting temperature \(en\) — scored 12 of 50 passages; the other 38 used the normalized query/,
        ),
      ).toBeTruthy();
    });

    it("stays silent on a pre-lever trace with no rerank_query key", () => {
      render(<TraceTables trace={fixtureTrace} initialTab="params" />);
      expect(screen.queryByText(/rerank query =/)).toBeNull();
    });
  });

  // Session 138 lane L-I: tabbed detail, delivered numbering, synthesis rows.
  describe("tabs and numbering (session 138 L-I)", () => {
    it("shows one section at a time under a labelled tablist, Router first", () => {
      render(<TraceTables trace={fixtureTrace} />);
      const tablist = screen.getByRole("tablist", { name: /trace details/i });
      expect(
        within(tablist)
          .getAllByRole("tab")
          .map((t) => t.textContent),
      ).toEqual(["Router", "Arms", "Fusion", "Rerank", "Parameters", "Raw"]);
      expect(screen.getByRole("tab", { name: "Router" }).getAttribute("aria-selected")).toBe(
        "true",
      );
      expect(screen.queryByRole("table", { name: "dense_text" })).toBeNull();
      openTab(/arms/i);
      expect(screen.getByRole("table", { name: "dense_text" })).toBeTruthy();
      expect(screen.queryByText("температура плавления стали")).toBeNull();
    });

    it("marks fused rows with the trace's retrieval numbering when no delivered map is given", () => {
      render(<TraceTables trace={fixtureTrace} initialTab="fusion" />);
      const selected = screen.getByRole("table", { name: /selected/i });
      expect(within(selected).getByText("#1")).toBeTruthy();
      expect(within(selected).getByText("#2")).toBeTruthy();
    });

    it("marks fused rows with the DELIVERED cite number when the answer's map is given", () => {
      const delivered = new Map([
        ["chunk-b", 4],
        ["chunk-a", 5],
      ]);
      render(<TraceTables trace={fixtureTrace} deliveredCites={delivered} initialTab="fusion" />);
      const selected = screen.getByRole("table", { name: /selected/i });
      expect(within(selected).getByText("[4]")).toBeTruthy();
      expect(within(selected).getByText("[5]")).toBeTruthy();
      expect(within(selected).queryByText("#1")).toBeNull();
    });

    it("ignores tagged page and tension rows of a synthesis trace's selected list", () => {
      const trace = {
        ...fixtureTrace,
        selected: [
          ...fixtureTrace.selected,
          { kind: "page", page_id: "p-1", title: "Steel" },
          { kind: "tension", tension_id: "t-1", ttype: "value", visibility: "shown" },
        ] as unknown as typeof fixtureTrace.selected,
      };
      render(<TraceTables trace={trace} initialTab="rerank" />);
      const rerank = screen.getByRole("table", { name: /rerank/i });
      expect(within(rerank).getAllByText("✓")).toHaveLength(2);
    });

    it("dims rerank rows under the floor", () => {
      render(<TraceTables trace={fixtureTrace} initialTab="rerank" />);
      const rerank = screen.getByRole("table", { name: /rerank/i });
      const rowOf = (score: string) => within(rerank).getByText(score).closest("tr");
      expect(rowOf("0.1100")?.className).toMatch(/belowFloor/);
      expect(rowOf("0.9300")?.className ?? "").not.toMatch(/belowFloor/);
    });

    it("shows the raw router, stages and selected jsonb", () => {
      render(<TraceTables trace={fixtureTrace} initialTab="raw" />);
      const raw = screen.getByLabelText(/raw trace/i);
      expect(raw.textContent).toContain('"ef_search": 120');
      expect(raw.textContent).toContain('"post_check": null');
    });
  });
});
