import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Citation } from "../api/types";
import { AnswerView, tightenMarks } from "./AnswerView";
import { LanguageDirections, directionMap } from "./bidi";

afterEach(cleanup);

function cite(n: number): Citation {
  return {
    cite_id: n,
    chunk_id: `chunk-${n}`,
    doc_id: `doc-${n}`,
    doc_title: `Doc ${n}`,
    page: null,
    char_start: 0,
    char_end: 5,
    visual: false,
  };
}

describe("AnswerView", () => {
  it("renders [n] refs as numbered source marks (accessible name 'Source n')", () => {
    const onCite = vi.fn();
    render(
      <AnswerView
        markdown={"Steel melts at 1500 C. [1] Aluminium differs. [2]"}
        citations={[cite(1), cite(2)]}
        onCiteClick={onCite}
      />,
    );
    const chip1 = screen.getByRole("button", { name: "Source 1" });
    const chip2 = screen.getByRole("button", { name: "Source 2" });
    expect(chip1).toBeTruthy();
    fireEvent.click(chip2);
    expect(onCite).toHaveBeenCalledWith(2);
    expect(onCite).not.toHaveBeenCalledWith(1);
  });

  it("leaves refs without a matching citation as plain text", () => {
    render(<AnswerView markdown={"Claim. [7]"} citations={[cite(1)]} onCiteClick={() => {}} />);
    expect(screen.queryByRole("button", { name: "Source 7" })).toBeNull();
    expect(screen.getByText(/\[7\]/)).toBeTruthy();
  });

  it("does not confuse [12] with [1] (non-prefix match)", () => {
    const onCite = vi.fn();
    render(
      <AnswerView markdown={"A. [12]"} citations={[cite(1), cite(12)]} onCiteClick={onCite} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Source 12" }));
    expect(onCite).toHaveBeenCalledWith(12);
    expect(screen.queryByRole("button", { name: "Source 1" })).toBeNull();
  });

  it("renders headings, paragraphs and lists", () => {
    render(
      <AnswerView
        markdown={"## Свойства\n\nПервый абзац. [1]\n\n- пункт один\n- пункт два"}
        citations={[cite(1)]}
        onCiteClick={() => {}}
      />,
    );
    expect(screen.getByRole("heading", { name: "Свойства" })).toBeTruthy();
    const items = screen.getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual(["пункт один", "пункт два"]);
  });

  it("renders ordered lists as <ol> with working citation chips", () => {
    const onCite = vi.fn();
    const { container } = render(
      <AnswerView
        markdown={"1. first item [1]\n2. second item [2]"}
        citations={[cite(1), cite(2)]}
        onCiteClick={onCite}
      />,
    );
    const ol = container.querySelector("ol");
    expect(ol).toBeTruthy();
    expect(ol!.querySelectorAll("li")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Source 2" }));
    expect(onCite).toHaveBeenCalledWith(2);
  });

  it("keeps a [n] chip clickable inside **bold** text", () => {
    const onCite = vi.fn();
    const { container } = render(
      <AnswerView
        markdown={"**Important fact. [1]**"}
        citations={[cite(1)]}
        onCiteClick={onCite}
      />,
    );
    const strong = container.querySelector("strong");
    expect(strong).toBeTruthy();
    expect(strong!.textContent).toContain("Important fact.");
    fireEvent.click(screen.getByRole("button", { name: "Source 1" }));
    expect(onCite).toHaveBeenCalledWith(1);
  });

  it("does not turn [n] inside code fences into anchors", () => {
    render(
      <AnswerView
        markdown={"```\narr[1] = x\n```\n\nCited. [1]"}
        citations={[cite(1)]}
        onCiteClick={() => {}}
      />,
    );
    // exactly one chip: the one outside the fence
    expect(screen.getAllByRole("button", { name: "Source 1" })).toHaveLength(1);
    expect(screen.getByText(/arr\[1\] = x/)).toBeTruthy();
  });

  it("renders a GFM table via the shared Markdown renderer", () => {
    const { container } = render(
      <AnswerView
        markdown={"| Grade | Yield |\n| --- | ---: |\n| VT6 | 850 MPa |"}
        citations={[]}
        onCiteClick={() => {}}
      />,
    );
    expect(container.querySelector("table")).toBeTruthy();
    expect(screen.getByRole("columnheader", { name: "Grade" })).toBeTruthy();
    expect(screen.getByText("850 MPa")).toBeTruthy();
  });

  // OI-27a: the composer emits a mechanical "> ⚖ Conflicting sources:" markdown
  // blockquote (src/km/retrieval/post_checks.py::append_tension_callouts) whose
  // structural coverage is guaranteed server-side; AnswerView's job is purely
  // presentational — render that exact block shape as a styled TensionCallout
  // instead of leaving it as raw blockquote text.
  describe("tension callout wiring (OI-27a)", () => {
    const TENSION_MD = [
      "Grade VT6 has a documented yield strength. [1]",
      "",
      "> ⚖ **Conflicting sources:** yield strength",
      "> - **350 MPa** — ГОСТ 380-2005, authority tier 1, 2020-01-01 [[claim:c-1]]",
      "> - **400 MPa** — internal memo, authority tier 3 [[claim:c-2]]",
      "",
      "Use the certified value for design work. [2]",
    ].join("\n");

    function tensionCitations(): Citation[] {
      return [cite(1), cite(2)];
    }

    it("renders exactly one styled ⚖ callout, not raw '>' blockquote text", () => {
      const { container } = render(
        <AnswerView markdown={TENSION_MD} citations={tensionCitations()} onCiteClick={() => {}} />,
      );
      expect(screen.getAllByText(/Conflicting sources/)).toHaveLength(1);
      expect(container.querySelector("blockquote")).toBeTruthy();
      // The raw markdown prefix must not leak through as literal text.
      expect(screen.queryByText(/^>/)).toBeNull();
      expect(container.textContent).not.toMatch(/>\s*⚖/);
    });

    it("renders each pole's value/source/tier/date and its claim as a source mark (review m9)", () => {
      // Session 138 lane L-FIX: replaces the raw "[[claim:…]]" text assertions — the marker is a source mark.
      const onClaim = vi.fn();
      const { container } = render(
        <AnswerView
          markdown={TENSION_MD}
          citations={tensionCitations()}
          onCiteClick={() => {}}
          onClaimSources={onClaim}
        />,
      );
      expect(screen.getByText("350 MPa")).toBeTruthy();
      expect(screen.getByText(/ГОСТ 380-2005/)).toBeTruthy();
      expect(screen.getByText("400 MPa")).toBeTruthy();
      expect(container.textContent).not.toContain("[[claim:");
      fireEvent.click(
        screen.getByRole("button", { name: /Sources for this value: internal memo/ }),
      );
      expect(onClaim).toHaveBeenCalledWith("c-2");
    });

    it("hide citations reaches the callout's marks", () => {
      const { container } = render(
        <AnswerView markdown={TENSION_MD} citations={tensionCitations()} hideCitations />,
      );
      expect(container.querySelector("blockquote")?.className).toMatch(/hideMarks/);
    });

    it("keeps the surrounding prose (with working citation chips) around the callout", () => {
      const onCite = vi.fn();
      render(
        <AnswerView markdown={TENSION_MD} citations={tensionCitations()} onCiteClick={onCite} />,
      );
      expect(screen.getByText(/Grade VT6 has a documented yield strength\./)).toBeTruthy();
      expect(screen.getByText(/Use the certified value for design work\./)).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "Source 1" }));
      expect(onCite).toHaveBeenCalledWith(1);
      fireEvent.click(screen.getByRole("button", { name: "Source 2" }));
      expect(onCite).toHaveBeenCalledWith(2);
    });

    it("leaves a malformed/unrecognized blockquote as plain markdown (never drops content)", () => {
      const md = "> just a quote, not a tension callout\n\nplain text after";
      render(<AnswerView markdown={md} citations={[]} onCiteClick={() => {}} />);
      expect(screen.getByText(/just a quote, not a tension callout/)).toBeTruthy();
      expect(screen.queryByText(/Conflicting sources/)).toBeNull();
    });
  });

  // Replaces "draft/final swap" (OI-777: AnswerView no longer has a draft mode — the page never renders draft
  // text). Session 138 L-A: mark states, the hide-citations display switch and the older-answer plain marks.
  describe("source marks (session 138 L-A)", () => {
    it("has no draft styling at all", () => {
      const { container } = render(<AnswerView markdown={"final answer"} citations={[]} />);
      expect((container.firstChild as HTMLElement).className).not.toMatch(/draft/);
    });

    it("fills the active cite's marks and reports hover in both directions", () => {
      const onHover = vi.fn();
      render(
        <AnswerView
          markdown={"One [1]. Two [2]. One again [1]."}
          citations={[cite(1), cite(2)]}
          activeCiteId={1}
          onCiteHover={onHover}
          citeLabel={(n) => `Doc ${n}`}
        />,
      );
      const ones = screen.getAllByRole("button", { name: "Source 1: Doc 1" });
      expect(ones).toHaveLength(2);
      for (const b of ones) expect(b.getAttribute("aria-pressed")).toBe("true");
      const two = screen.getByRole("button", { name: "Source 2: Doc 2" });
      expect(two.getAttribute("aria-pressed")).toBe("false");
      fireEvent.mouseEnter(two);
      expect(onHover).toHaveBeenLastCalledWith(2);
      fireEvent.mouseLeave(two);
      expect(onHover).toHaveBeenLastCalledWith(null);
    });

    it("emphasises the rail-hovered cite and lets the other marks recede", () => {
      const { container } = render(
        <AnswerView markdown={"A [1]. B [2]."} citations={[cite(1), cite(2)]} hoverCiteId={2} />,
      );
      expect((container.firstChild as HTMLElement).className).toMatch(/focusing/);
      const two = container.querySelector('[data-cite="2"]') as HTMLElement;
      expect(two.className).toMatch(/markHover/);
      const one = container.querySelector('[data-cite="1"]') as HTMLElement;
      expect(one.className).not.toMatch(/markHover/);
    });

    it("hide citations is display-only: marks stay in the DOM, flagged hidden (OI-786)", () => {
      const { container } = render(
        <AnswerView markdown={"A [1]."} citations={[cite(1)]} hideCitations />,
      );
      const root = container.firstChild as HTMLElement;
      expect(root.getAttribute("data-hide-citations")).toBe("true");
      expect(root.className).toMatch(/hideCites/);
      expect(container.querySelector('[data-cite="1"]')).toBeTruthy();
    });

    it("citations=null (older answer) renders every [n] as a plain, inert mark", () => {
      const onCite = vi.fn();
      const { container } = render(
        <AnswerView markdown={"A [1]. B [9]."} citations={null} onCiteClick={onCite} />,
      );
      expect(screen.queryAllByRole("button")).toHaveLength(0);
      const marks = container.querySelectorAll("[data-cite]");
      expect(Array.from(marks).map((m) => m.textContent)).toEqual(["[1]", "[9]"]);
    });

    it("keeps a run of marks and the punctuation after it on one line (review M7)", () => {
      const { container } = render(
        <AnswerView
          markdown={"World Champion [2][3]. Next [1], then."}
          citations={[cite(1), cite(2), cite(3)]}
        />,
      );
      const groups = container.querySelectorAll('[class*="citeGroup"]');
      expect(groups).toHaveLength(2);
      expect(groups[0].querySelectorAll("[data-cite]")).toHaveLength(2);
      expect(groups[0].textContent).toBe("23.");
      expect(groups[1].textContent).toBe("1,");
    });

    it("an unknown [n] stays plain text, outside any mark group", () => {
      const { container } = render(
        <AnswerView markdown={"In [2024] it rose [1]."} citations={[cite(1)]} />,
      );
      expect(container.textContent).toContain("In [2024] it rose");
      expect(container.querySelectorAll("[data-cite]")).toHaveLength(1);
    });

    it("tightenMarks drops the blank before a mark for display only, never inside code", () => {
      expect(tightenMarks("States [15]. Then [1][2], done")).toBe("States[15]. Then[1][2], done");
      expect(tightenMarks("`a [1]` and\n```\nb [2]\n```")).toBe("`a [1]` and\n```\nb [2]\n```");
      expect(tightenMarks("[3] leads")).toBe("[3] leads");
    });
  });
});

describe("AnswerView direction (Farsi DESIGN §2.10 item 1)", () => {
  const dirs = directionMap([
    { code: "fa", direction: "rtl" },
    { code: "en", direction: "ltr" },
  ]);

  it("sets dir + lang on the answer root from the answer language", () => {
    const { container } = render(
      <LanguageDirections.Provider value={dirs}>
        <AnswerView markdown={"سلام [1]"} citations={[cite(1)]} language="fa" />
      </LanguageDirections.Provider>,
    );
    const root = container.firstElementChild as HTMLElement;
    expect(root.getAttribute("dir")).toBe("rtl");
    expect(root.getAttribute("lang")).toBe("fa");
  });

  it("an ltr language gets dir=ltr; no provider or no language gets dir=auto", () => {
    const { container, rerender } = render(
      <LanguageDirections.Provider value={dirs}>
        <AnswerView markdown={"Hello"} citations={[]} language="en" />
      </LanguageDirections.Provider>,
    );
    expect((container.firstElementChild as HTMLElement).getAttribute("dir")).toBe("ltr");
    rerender(<AnswerView markdown={"Hello"} citations={[]} language="fa" />);
    expect((container.firstElementChild as HTMLElement).getAttribute("dir")).toBe("auto");
    rerender(<AnswerView markdown={"Hello"} citations={[]} />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.getAttribute("dir")).toBe("auto");
    expect(root.hasAttribute("lang")).toBe(false);
  });
});

describe("tightenMarks with Persian digits (Farsi DESIGN §2.10 item 4)", () => {
  it("drops the blank before a delivered [۱] only", () => {
    expect(tightenMarks("الف [۱].", new Set([1]))).toBe("الف[۱].");
    expect(tightenMarks("سال [۲۰۲۴]", new Set([1]))).toBe("سال [۲۰۲۴]");
  });
});
