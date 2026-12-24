// The item list reads the API-CONTRACT v1.1 C5 page object ({items, total, page, page_size}); found broken by the
// FIX1 LXC end-to-end (the Results page crashed on `.map` of the page object).
import { cleanup, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { setTransport } from "../api/client";
import type { ItemPage } from "../api/types";
import { renderAt } from "../test/utils";
import { ItemDrawer, ItemExplorer } from "./ItemExplorer";

afterEach(() => {
  cleanup();
  setTransport(null);
});

describe("ItemExplorer", () => {
  it("renders the rows of a C5 page and disables Next on the last page", async () => {
    const page: ItemPage = {
      items: [
        { unit_id: "q-en-1", item_id: "q-en-1", language: "en", topic: "hydro", family: "point", score: 72.4, issues: ["G-CITE"] },
        { unit_id: "q-ru-1", item_id: "q-ru-1", language: "ru", topic: "seismo", family: "synthesis", score: 50, issues: [] },
      ],
      total: 2,
      page: 1,
      page_size: 25,
    };
    const paths: string[] = [];
    setTransport(async (_m, path) => {
      paths.push(path);
      return { status: 200, body: page };
    });
    renderAt(
      <ItemExplorer runId="r1" suite="generate" filters={{ language: "", topic: "", family: "", issue: "" }} setFilters={() => {}} onOpen={() => {}} />,
    );
    expect(await screen.findByText("q-en-1")).toBeTruthy();
    expect(screen.getByText("q-ru-1")).toBeTruthy();
    expect((screen.getByRole("button", { name: "Next page" }) as HTMLButtonElement).disabled).toBe(true);
    expect(paths.some((p) => p.includes("page_size=200"))).toBe(true);
  });

  it("formats scores with the headline format and reads the selected scoring (m4, m7)", async () => {
    const page: ItemPage = {
      items: [{ unit_id: "q-en-1", item_id: "q-en-1", language: "en", topic: null, family: null, score: 66.66666666666667, issues: [] }],
      total: 1,
      page: 1,
      page_size: 25,
    };
    const paths: string[] = [];
    setTransport(async (_m, path) => {
      paths.push(path);
      if (path.includes("/items/")) return { status: 200, body: { input: {}, calls: [], delivered: {}, judge: {}, metrics: {}, score: 66.66666666666667 } };
      return { status: 200, body: page };
    });
    renderAt(
      <>
        <ItemExplorer runId="r1" suite="generate" scoring="s-old" filters={{ language: "", topic: "", family: "", issue: "" }} setFilters={() => {}} onOpen={() => {}} />
        <ItemDrawer runId="r1" suite="generate" unit="q-en-1" scoring="s-old" fmt="score100" onClose={() => {}} />
      </>,
    );
    expect(await screen.findByText("66.7")).toBeTruthy();
    expect(screen.queryByText("66.66666666666667")).toBeNull();
    expect(await screen.findByText("Score 66.7")).toBeTruthy();
    const listCalls = paths.filter((p) => p.includes("/items?"));
    expect(listCalls.length).toBeGreaterThan(0);
    expect(listCalls.every((p) => p.includes("scoring=s-old"))).toBe(true);
    expect(paths.some((p) => p.includes("/items/generate/q-en-1?scoring=s-old"))).toBe(true);
  });

  it("leaves scoring off the query for the current scoring", async () => {
    const paths: string[] = [];
    setTransport(async (_m, path) => {
      paths.push(path);
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 25 } };
    });
    renderAt(<ItemExplorer runId="r1" suite="generate" filters={{ language: "", topic: "", family: "", issue: "" }} setFilters={() => {}} onOpen={() => {}} />);
    await screen.findByText("No items match these filters.");
    expect(paths.some((p) => p.includes("scoring="))).toBe(false);
  });
});
