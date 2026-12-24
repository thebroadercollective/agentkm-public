import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Citation } from "../api/types";
import { Markdown } from "./Markdown";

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

describe("Markdown", () => {
  it("renders [n] refs as clickable citation anchors", () => {
    const onCite = vi.fn();
    render(
      <Markdown
        markdown={"Steel melts at 1500 C. [1] Aluminium differs. [2]"}
        citations={[cite(1), cite(2)]}
        onCiteClick={onCite}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "[2]" }));
    expect(onCite).toHaveBeenCalledWith(2);
  });

  it("renders headings, paragraphs and lists", () => {
    render(<Markdown markdown={"## Свойства\n\nAbзац.\n\n- one\n- two"} />);
    expect(screen.getByRole("heading", { name: "Свойства" })).toBeTruthy();
    expect(screen.getAllByRole("listitem").map((li) => li.textContent)).toEqual(["one", "two"]);
  });

  it("does not require citations/onCiteClick (defaults to none)", () => {
    render(<Markdown markdown={"Plain page text, no refs."} />);
    expect(screen.getByText("Plain page text, no refs.")).toBeTruthy();
  });

  it("does not turn [n] inside code fences into anchors", () => {
    render(<Markdown markdown={"```\narr[1] = x\n```\n\nCited. [1]"} citations={[cite(1)]} />);
    expect(screen.getAllByRole("button", { name: "[1]" })).toHaveLength(1);
  });

  it("renders a GFM table with a header row and body rows", () => {
    const md = [
      "| Property | Value |",
      "| --- | --- |",
      "| Density | 7.85 g/cm3 |",
      "| Melting | 1500 C |",
    ].join("\n");
    render(<Markdown markdown={md} />);
    const table = screen.getByRole("table");
    expect(table).toBeTruthy();
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers).toEqual(["Property", "Value"]);
    expect(screen.getByText("Density")).toBeTruthy();
    expect(screen.getByText("7.85 g/cm3")).toBeTruthy();
    expect(screen.getByText("Melting")).toBeTruthy();
  });

  // Farsi DESIGN §2.10 item 5: GFM `---:` / `:---` map to the LOGICAL end / start (pixel-identical in LTR; an
  // rtl answer's numeric column then aligns to its own end). Was `right` before session 141b.
  it("respects GFM table column alignment (end-aligned numeric column, logical)", () => {
    const md = ["| Name | Impact |", "| :--- | ---: |", "| A | 0.91 |"].join("\n");
    const { container } = render(<Markdown markdown={md} />);
    const cells = Array.from(container.querySelectorAll("td"));
    const impactCell = cells.find((c) => c.textContent === "0.91")!;
    expect(impactCell.getAttribute("style") ?? "").toMatch(/text-align:\s*end/);
    const nameCell = cells.find((c) => c.textContent === "A")!;
    expect(nameCell.getAttribute("style") ?? "").toMatch(/text-align:\s*start/);
  });

  it("renders citation chips and bold text inside table cells", () => {
    const onCite = vi.fn();
    const md = ["| Claim | Source |", "| --- | --- |", "| **Steel melts.** [1] | tier 1 |"].join(
      "\n",
    );
    render(<Markdown markdown={md} citations={[cite(1)]} onCiteClick={onCite} />);
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));
    expect(onCite).toHaveBeenCalledWith(1);
    expect(screen.getByText("Steel melts.").tagName).toBe("STRONG");
  });

  it("does not treat a plain paragraph containing a pipe as a table (no separator row)", () => {
    render(<Markdown markdown={"a | b not a table"} />);
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("supports the ordered/unordered list + citation regression case verbatim", () => {
    const onCite = vi.fn();
    const { container } = render(
      <Markdown
        markdown={"1. first item [1]\n2. second item [2]"}
        citations={[cite(1), cite(2)]}
        onCiteClick={onCite}
      />,
    );
    const ol = container.querySelector("ol");
    expect(ol).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "[2]" }));
    expect(onCite).toHaveBeenCalledWith(2);
  });

  it("renders a `>`-prefixed tension callout inside a <blockquote>, formatting intact (gate M3)", () => {
    // The mechanical render_tensions callout as it reaches a PAGE's Markdown
    // (PageView has already turned `[[claim:…]]` into an inert `[claim]` code
    // badge; the `>` blockquote lines flow straight through).
    const md = [
      "Intro paragraph.",
      "",
      "> ⚖ **Conflicting sources:** melting point of VT6",
      "> - value **1660 °C** `[claim]`",
      "> - value **1668 °C** `[claim]`",
      "",
      "Outro.",
    ].join("\n");
    const { container } = render(<Markdown markdown={md} />);

    const quote = container.querySelector("blockquote");
    expect(quote).toBeTruthy();
    // The ⚖ header keeps its bold run (no literal leading ">").
    const strong = quote!.querySelector("strong");
    expect(strong?.textContent).toBe("Conflicting sources:");
    expect(quote!.textContent).toContain("⚖");
    // Bullets inside the quote render as list items, not run-on text.
    expect(quote!.querySelectorAll("li")).toHaveLength(2);
    // No literal blockquote marker leaks into the rendered text.
    expect(quote!.textContent).not.toContain(">");
  });

  it("wraps the rendered table in its own horizontal-overflow container (#10)", () => {
    const md = ["| Property | Value |", "| --- | --- |", "| Density | 7.85 g/cm3 |"].join("\n");
    const { container } = render(<Markdown markdown={md} />);
    const table = screen.getByRole("table");
    const wrap = table.parentElement!;
    expect(wrap).not.toBe(container.querySelector(".markdown"));
    expect(wrap.className).toMatch(/tableWrap/);
  });

  it("renders a table with short (single-hyphen / centered) GFM delimiter cells (#12)", () => {
    const md = ["| A | B |", "| :-: | :- |", "| x | y |"].join("\n");
    render(<Markdown markdown={md} />);
    const table = screen.getByRole("table");
    expect(table).toBeTruthy();
    expect(screen.getByText("x")).toBeTruthy();
    expect(screen.getByText("y")).toBeTruthy();
  });

  it("applies an optional className to the wrapper alongside the base class", () => {
    const { container } = render(<Markdown markdown={"hi"} className="custom" />);
    const wrapper = container.firstElementChild as HTMLElement;
    expect(wrapper.className).toMatch(/custom/);
  });

  // Session 138 lane L-FIX (frontend review M3): the post-check can strip every row of a table; a header +
  // separator with no body renders nothing, never an empty table.
  it("renders no table for a header + separator with zero body rows", () => {
    const md = "Before.\n\n| Row | Shift |\n| --- | --- |\n\nAfter.";
    const { container } = render(<Markdown markdown={md} />);
    expect(container.querySelector("table")).toBeNull();
    expect(container.textContent).not.toContain("Row");
    expect(screen.getByText("Before.")).toBeTruthy();
    expect(screen.getByText("After.")).toBeTruthy();
  });

  it("a zero-body table at the very end renders nothing either", () => {
    const { container } = render(<Markdown markdown={"Text.\n| a | b |\n|---|---|"} />);
    expect(container.querySelector("table")).toBeNull();
    expect(container.textContent).toBe("Text.");
  });

  // Review m11: headings get the inline pass.
  it("renders bold, code and citation marks inside headings", () => {
    const onCite = vi.fn();
    const { container } = render(
      <Markdown
        markdown={"## **Bold** and `code` [1]"}
        citations={[cite(1)]}
        onCiteClick={onCite}
      />,
    );
    const h = container.querySelector("h2") as HTMLElement;
    expect(h.querySelector("strong")?.textContent).toBe("Bold");
    expect(h.querySelector("code")?.textContent).toBe("code");
    expect(h.textContent).not.toContain("**");
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));
    expect(onCite).toHaveBeenCalledWith(1);
  });
});

describe("Markdown right-to-left (Farsi DESIGN §2.10 item 4)", () => {
  it("accepts Persian and Arabic-Indic digit citation marks as their ASCII cite ids", () => {
    const onCite = vi.fn();
    render(
      <Markdown
        markdown={"جمله اول [۱]. جمله دوم [١٢]."}
        citations={[cite(1), cite(12)]}
        onCiteClick={onCite}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "[1]" }));
    fireEvent.click(screen.getByRole("button", { name: "[12]" }));
    expect(onCite).toHaveBeenCalledWith(1);
    expect(onCite).toHaveBeenCalledWith(12);
  });

  it("keeps Persian trailing punctuation (، ؛ ؟ « ») inside the citation group", () => {
    const { container } = render(
      <Markdown markdown={"الف [1]، ب [1]؛ پ [1]؟ ت [1]»"} citations={[cite(1)]} />,
    );
    const groups = Array.from(container.querySelectorAll("span")).map((s) => s.textContent);
    expect(groups).toEqual(["[1]،", "[1]؛", "[1]؟", "[1]»"]);
  });

  it("an opening « after a mark also stays with it", () => {
    const { container } = render(<Markdown markdown={"الف [1]« ب"} citations={[cite(1)]} />);
    expect(container.querySelector("span")?.textContent).toBe("[1]«");
  });

  it("code and pre are dir=ltr", () => {
    const { container } = render(<Markdown markdown={"متن `x = 1` متن\n\n```\nfoo()\n```"} />);
    const codes = Array.from(container.querySelectorAll("code"));
    expect(codes[0].getAttribute("dir")).toBe("ltr");
    expect(container.querySelector("pre")?.getAttribute("dir")).toBe("ltr");
  });
});

// Lane s147-inlinepics (owner R-147-23): `afterCites` places items UNDER the sentence carrying their marks.
describe("Markdown afterCites (items under the citing sentence)", () => {
  const item = (n: number) => ({
    key: `k-${n}`,
    node: <span data-testid={`item-${n}`}>item {n}</span>,
  });
  const after = (ids: readonly number[]) => ids.map(item);

  it("without the hook nothing is placed and the markup is unchanged", () => {
    const md =
      "## Head [1]\n\nOne [1]. Two [2].\n\n- li [1]\n\n| a | b |\n| --- | --- |\n| x [2] | y |";
    const { container } = render(<Markdown markdown={md} citations={[cite(1), cite(2)]} />);
    const plain = container.innerHTML;
    cleanup();
    const { container: c2 } = render(
      <Markdown markdown={md} citations={[cite(1), cite(2)]} afterCites={() => []} />,
    );
    expect(c2.innerHTML).toBe(plain);
    expect(plain).not.toContain("data-after-cites");
  });

  it("a heading's or a table cell's items are placed after the block, never inside it", () => {
    render(
      <Markdown
        markdown={"## Rated values [1]\n\n| part | value |\n| --- | --- |\n| pump | 5 MPa [2] |"}
        citations={[cite(1), cite(2)]}
        afterCites={after}
      />,
    );
    const heading = screen.getByRole("heading");
    expect(heading.querySelector("[data-testid]")).toBeNull();
    expect(heading.nextElementSibling?.querySelector("[data-testid='item-1']")).toBeTruthy();
    const table = document.querySelector("table") as HTMLElement;
    expect(table.querySelector("[data-testid]")).toBeNull();
    expect(
      table.parentElement?.nextElementSibling?.querySelector("[data-testid='item-2']"),
    ).toBeTruthy();
  });

  it("a mark inside bold is placed after the bold, at the end of its sentence", () => {
    render(
      <Markdown
        markdown={"**Rated 5 MPa [1].** Next sentence."}
        citations={[cite(1)]}
        afterCites={after}
      />,
    );
    const strong = document.querySelector("strong") as HTMLElement;
    expect(strong.querySelector("[data-testid]")).toBeNull();
    const html = (document.querySelector("p") as HTMLElement).innerHTML;
    expect(html.indexOf("</strong>")).toBeLessThan(html.indexOf("item-1"));
    expect(html.indexOf("item-1")).toBeLessThan(html.indexOf("Next sentence"));
  });

  it("a mark that renders no chip (an unknown ref) asks for nothing", () => {
    const seen: number[][] = [];
    render(
      <Markdown
        markdown={"Known [1]. Unknown [7]."}
        citations={[cite(1)]}
        afterCites={(ids) => {
          seen.push([...ids]);
          return [];
        }}
      />,
    );
    expect(seen.flat()).toEqual([1]);
  });

  it("a mark at the very end of a block with no punctuation still places under it; a key is placed once", () => {
    render(
      <Markdown
        markdown={"Ends here [1]\n\nAnd again [1]."}
        citations={[cite(1)]}
        afterCites={after}
      />,
    );
    expect(screen.getAllByTestId("item-1").length).toBe(1);
    expect(document.querySelectorAll("p")[0].querySelector("[data-testid='item-1']")).toBeTruthy();
  });

  it("a Chinese full-width sentence end needs no blank: a mid-sentence mark places under its own sentence (L-2)", () => {
    render(
      <Markdown
        markdown={"泵的额定压力为5兆帕[1]，型号为P-100。下一句没有引用。"}
        citations={[cite(1)]}
        afterCites={after}
      />,
    );
    const html = (document.querySelector("p") as HTMLElement).innerHTML;
    expect(html.indexOf("型号为P-100。")).toBeLessThan(html.indexOf("item-1"));
    expect(html.indexOf("item-1")).toBeLessThan(html.indexOf("下一句没有引用"));
  });

  it("a full-width terminator with its closing quote ends the sentence before the next one (L-2)", () => {
    render(
      <Markdown
        markdown={"他说[1]“额定压力为5兆帕！”随后测试结束？最后一句。"}
        citations={[cite(1)]}
        afterCites={after}
      />,
    );
    const html = (document.querySelector("p") as HTMLElement).innerHTML;
    expect(html.indexOf("为5兆帕！”")).toBeLessThan(html.indexOf("item-1"));
    expect(html.indexOf("item-1")).toBeLessThan(html.indexOf("随后测试结束"));
  });

  it("decimal points and abbreviations without a following blank do not end the sentence", () => {
    render(
      <Markdown
        markdown={"Rated [1] at 2.5 MPa per T10.A, then stops. Next."}
        citations={[cite(1)]}
        afterCites={after}
      />,
    );
    const html = (document.querySelector("p") as HTMLElement).innerHTML;
    expect(html.indexOf("then stops.")).toBeLessThan(html.indexOf("item-1"));
    expect(html.indexOf("item-1")).toBeLessThan(html.indexOf("Next."));
  });
});
