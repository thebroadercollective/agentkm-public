import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { TraceRow } from "../../api/types";
import { fixtureTrace } from "../TraceTables.fixture";
import { AnswerPanel } from "./AnswerPanel";
import { fixtureFloorMissTrace, fixtureSynthTrace } from "./inspector.fixture";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn(), chunkView: vi.fn(() => new Promise(() => undefined)) };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderPanel(trace: TraceRow) {
  return render(
    <MemoryRouter>
      <AnswerPanel trace={trace} />
    </MemoryRouter>,
  );
}

describe("AnswerPanel", () => {
  it("shows the full question, the trace id and a link back to Ask", () => {
    renderPanel(fixtureSynthTrace);
    expect(screen.getByText("At what temperature does steel melt?")).toBeTruthy();
    expect(screen.getByText(fixtureSynthTrace.trace_id)).toBeTruthy();
    expect(screen.getByRole("link", { name: /open in ask/i }).getAttribute("href")).toBe(
      `/ask/${fixtureSynthTrace.trace_id}`,
    );
  });

  it("renders the full delivered answer with live citation marks and its status", () => {
    renderPanel(fixtureSynthTrace);
    expect(screen.getByText(/Steel melts at about 1,450 °C/)).toBeTruthy();
    expect(screen.getByText(/Carbon lowers it/)).toBeTruthy();
    expect(screen.getByText("confirmed")).toBeTruthy();
    // session 138 L-A: marks are numbered source marks named "Source n: <title>"
    expect(screen.getByRole("button", { name: /^Source 3/ })).toBeTruthy();
  });

  it("clicking a [n] mark lights the matching entry of the sources list", () => {
    renderPanel(fixtureSynthTrace);
    fireEvent.click(screen.getByRole("button", { name: /^Source 3/ }));
    // session 138 L-A: the sources rail entry (li#source-3) is lit; its title button is pressed
    const entry = document.getElementById("source-3")!;
    expect(entry.textContent).toContain("Handbook of alloys");
    const title = Array.from(entry.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Handbook of alloys"),
    )!;
    expect(title.getAttribute("aria-pressed")).toBe("true");
  });

  it("collapses and re-opens the answer", () => {
    renderPanel(fixtureSynthTrace);
    const toggle = screen.getByRole("button", { name: /hide answer/i });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(toggle);
    expect(screen.queryByText(/Steel melts at about/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /show answer/i }));
    expect(screen.getByText(/Steel melts at about/)).toBeTruthy();
  });

  it("says so when the citations are null, and renders [n] as the same inert plain marks as Ask", () => {
    // Session 138 lane L-FIX (review m6): replaces the literal "[1]" text assertion — null passes through.
    const { container } = renderPanel(fixtureFloorMissTrace);
    expect(screen.getByText(/citations for this answer were not stored/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Source 1/ })).toBeNull();
    expect(screen.getByText(/Steel has a long history/)).toBeTruthy();
    const plain = container.querySelector('[data-cite="1"]') as HTMLElement;
    expect(plain.tagName).toBe("SPAN");
    expect(plain.className).toMatch(/markPlain/);
    expect(screen.queryByRole("complementary", { name: /citations/i })).toBeNull();
  });

  it("says so when there is no stored answer, or the server sends none", () => {
    renderPanel({ ...fixtureTrace, answer: null });
    expect(screen.getByText(/No answer is stored for this trace/)).toBeTruthy();
    cleanup();
    renderPanel(fixtureTrace);
    expect(screen.getByText(/does not return the answer with the trace/)).toBeTruthy();
    // the question still shows (falls back to the stored query)
    expect(screen.getAllByText("температура плавления стали").length).toBeGreaterThan(0);
  });
});
