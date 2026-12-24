import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { TraceRow } from "../../api/types";
import { fixtureTrace } from "../TraceTables.fixture";
import { fixtureFloorMissTrace, fixtureSynthTrace } from "./inspector.fixture";
import { RetrievalStory } from "./RetrievalStory";
import { ScoreChart } from "./ScoreChart";
import { buildTraceModel } from "./traceModel";

afterEach(cleanup);

function renderStory(trace: TraceRow) {
  return render(<RetrievalStory trace={trace} model={buildTraceModel(trace)} />);
}

describe("RetrievalStory", () => {
  it("tells the pipeline in order: router, arms, fusion, rerank, delivered, composer", () => {
    renderStory(fixtureSynthTrace);
    const titles = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(titles).toEqual([
      "Router",
      "Candidate arms",
      "Fusion",
      "Rerank",
      "Delivered context",
      "Composer and checks",
    ]);
  });

  it("draws the funnel with the trace's own counts", () => {
    renderStory(fixtureSynthTrace);
    const funnel = screen.getByRole("list", { name: /retrieval funnel/i });
    const rows = within(funnel)
      .getAllByRole("listitem")
      .map((r) => r.textContent);
    expect(rows).toEqual([
      "Candidates from the arms4",
      "Scored by the reranker4",
      "At or above the floor2",
      "Passages kept for the answer2",
    ]);
    expect(within(funnel).getByText(/\+ 2 knowledge pages/)).toBeTruthy();
  });

  it("states the rerank cut in numbers", () => {
    renderStory(fixtureSynthTrace);
    expect(screen.getByText(/2 of 4 at or above τ 0\.30 · keep_top 12 · kept 2/)).toBeTruthy();
  });

  it("makes a floor miss obvious: an alert naming the best score and the floor", () => {
    renderStory(fixtureFloorMissTrace);
    const note = screen.getByRole("note");
    expect(note.textContent).toMatch(/No passage cleared the relevance floor/);
    expect(note.textContent).toMatch(/Best score 0\.276 against τ 0\.50/);
    expect(note.textContent).toMatch(/written from 2 knowledge pages only/);
  });

  it("does not raise the floor alert when passages cleared it", () => {
    renderStory(fixtureSynthTrace);
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("lists the delivered context in DELIVERED numbering from the answer's citations", () => {
    renderStory(fixtureSynthTrace);
    const list = screen.getByRole("list", { name: /delivered context/i });
    const items = within(list)
      .getAllByRole("listitem")
      .map((li) => li.textContent);
    expect(items).toEqual([
      "[1]pageSteel",
      "[2]pageMelting point",
      "[3]passageHandbook of alloys0.930",
      "[4]passageMetallurgy notes0.510",
    ]);
    expect(screen.getByText(/2 pages \+ 2 passages \+ 2 digests/)).toBeTruthy();
  });

  it("falls back to the trace's rows and says why when citations are not reconstructible", () => {
    renderStory(fixtureFloorMissTrace);
    expect(screen.getByText(/delivered numbering for this answer was not stored/i)).toBeTruthy();
    const list = screen.getByRole("list", { name: /delivered context/i });
    // pages carry no number in retrieval order (never a delivered-looking [n])
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual(["–pageSteel", "–pageMelting point"]);
  });

  it("shows the composer's attempts, checks, coverage buckets and the tier-3 pass", () => {
    renderStory(fixtureSynthTrace);
    expect(screen.getByText(/2 attempts · status confirmed/)).toBeTruthy();
    expect(screen.getByText("Citation check")).toBeTruthy();
    expect(screen.getByText("Tension check")).toBeTruthy();
    expect(screen.getByText(/of 5 documents in the pool \(4 passages\) · cov-v2/)).toBeTruthy();
    expect(screen.getByText("Checked, not kept")).toBeTruthy();
    expect(screen.getByText("map_reduce")).toBeTruthy();
    expect(screen.getByText(/3 passages → 2 digests \(2 shipped\)/)).toBeTruthy();
    expect(screen.getByText(/5 kept · 1 dropped/)).toBeTruthy();
  });

  it("numbers passages by retrieval #n when listed from the trace", () => {
    renderStory({
      ...fixtureSynthTrace,
      answer: { ...fixtureSynthTrace.answer!, citations: null },
    });
    const list = screen.getByRole("list", { name: /delivered context/i });
    const items = within(list)
      .getAllByRole("listitem")
      .map((li) => li.textContent);
    expect(items.slice(2)).toEqual([
      "#1passagepassage chunk-b0.930",
      "#2passagepassage chunk-a0.510",
    ]);
  });

  it("says so when the trace has no answer row, or the server sends none", () => {
    renderStory({ ...fixtureTrace, answer: null });
    expect(screen.getByText(/No answer row is stored for this trace/)).toBeTruthy();
    cleanup();
    renderStory(fixtureTrace);
    expect(screen.getByText(/does not return the answer with the trace/)).toBeTruthy();
  });

  it("names the router's path and the normalized query only when it differs", () => {
    renderStory(fixtureSynthTrace);
    expect(screen.getByText("point+synthesis")).toBeTruthy();
    expect(screen.getByText("температура плавления стали")).toBeTruthy();
    cleanup();
    renderStory(fixtureTrace);
    expect(screen.getByText("same as the question")).toBeTruthy();
  });
});

describe("ScoreChart", () => {
  it("draws one bar per scored passage, the floor line and the keep_top cut", () => {
    const m = buildTraceModel(fixtureTrace);
    const { container } = render(<ScoreChart points={m.points} tau={0.3} keepTop={3} />);
    expect(container.querySelectorAll("rect")).toHaveLength(4);
    expect(screen.getByText("floor τ 0.30")).toBeTruthy();
    expect(screen.getByText("keep_top 3")).toBeTruthy();
    expect(screen.getByRole("img").getAttribute("aria-label")).toBe(
      "4 passages scored; best 0.930; floor 0.30; 2 at or above the floor",
    );
  });

  it("omits the cut when keep_top is not inside the pool", () => {
    const m = buildTraceModel(fixtureTrace);
    render(<ScoreChart points={m.points} tau={0.3} keepTop={38} />);
    expect(screen.queryByText(/keep_top/)).toBeNull();
  });

  it("says so when nothing was scored", () => {
    render(<ScoreChart points={[]} tau={0.5} keepTop={38} />);
    expect(screen.getByText(/No passage was scored/)).toBeTruthy();
  });
});
