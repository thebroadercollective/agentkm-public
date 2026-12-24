// Lane s147-inlinepics (owner R-147-23 option (B)): a cited picture is shown INLINE in the answer, under the sentence
// that cites it, as well as in the sources rail. The server names the pictures (`pictures`, src/km/api/cited_pictures.py);
// these tests pin what the answer view does with them:
//  * placement: under the citing sentence (inside its paragraph / list item), once per answer;
//  * INV.01: only for a citation the text MARKS and the delivered list holds — never an uncited source's picture;
//  * scope (CONTRACTS C-C 3.1): in scope `mine` only an always-personal /me/store/pages/ URL is ever rendered;
//  * small, lazy, click to enlarge; alt text from the figure's own label, else where it is from; a picture that
//    fails to load is not shown.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it } from "vitest";

import type { RequestScope } from "../api/scope";
import type { AnswerPicture, Citation } from "../api/types";
import { AnswerView, pictureItems } from "./AnswerView";
import { pictureAlt } from "./CitedPicture";
import { StaticScopeProvider } from "./scope/ScopeContext";

afterEach(cleanup);

const SHA = "a".repeat(64);
const crop = (n: number) => `/derived/pages/${SHA}/0001-f0${n}.png`;
const mineCrop = (n: number) => `/me/store/pages/${SHA}/0001-f0${n}.png`;

function cite(n: number, title = `Doc ${n}`): Citation {
  return {
    cite_id: n,
    kind: "chunk",
    ref_id: `chunk-${n}`,
    title,
    page_kind: null,
    source_type: "pdf",
    language: "en",
    page: null,
    visual: false,
  };
}

function pic(n: number, over: Partial<AnswerPicture> = {}): AnswerPicture {
  return {
    cite_id: n,
    chunk_id: `chunk-${n}`,
    url: crop(n),
    page: 1,
    page_url: null,
    label: null,
    ...over,
  };
}

const CITES = [cite(1), cite(2), cite(3), cite(4)];

function show(ui: ReactElement, scope: RequestScope = "corpus") {
  return render(<StaticScopeProvider scope={scope}>{ui}</StaticScopeProvider>);
}

const imgs = () => Array.from(document.querySelectorAll<HTMLImageElement>("img"));
const srcs = () => imgs().map((i) => i.getAttribute("src"));

describe("cited pictures inline in the answer (R-147-23)", () => {
  it("shows each cited picture under the sentence that cites it, inside its paragraph", () => {
    show(
      <AnswerView
        markdown={"The pump is rated 5 MPa [1]. The flow is 120 m3/h [2]. Prose only [3]."}
        citations={CITES}
        pictures={[pic(1), pic(2)]}
      />,
    );
    expect(srcs()).toEqual([crop(1), crop(2)]);
    const p = document.querySelector("p") as HTMLElement;
    // document order inside the ONE paragraph: sentence 1, its picture, sentence 2, its picture, sentence 3
    const html = p.innerHTML;
    const at = (needle: string) => html.indexOf(needle);
    expect(at("The pump is rated")).toBeLessThan(at(crop(1)));
    expect(at(crop(1))).toBeLessThan(at("The flow is"));
    expect(at("The flow is")).toBeLessThan(at(crop(2)));
    expect(at(crop(2))).toBeLessThan(at("Prose only"));
    // the placed pictures sit right after their sentence's marks
    const placed = p.querySelectorAll("[data-after-cites]");
    expect(placed.length).toBe(2);
    expect(placed[0].previousElementSibling?.querySelector("[data-cite='1']")).toBeTruthy();
  });

  it("never shows a picture for a source the text does not cite, or one the delivered list does not hold (INV.01)", () => {
    show(
      <AnswerView
        markdown={"Only this is cited [1]."}
        citations={[cite(1), cite(4)]}
        pictures={[pic(1), pic(4), pic(9)]}
      />,
    );
    // [4] is delivered but uncited; [9] is not delivered at all
    expect(srcs()).toEqual([crop(1)]);
  });

  it("a mark in mid-sentence places its picture at the end of that sentence", () => {
    show(
      <AnswerView
        markdown={"The unit [1] runs at rated speed. A second sentence follows."}
        citations={CITES}
        pictures={[pic(1)]}
      />,
    );
    const html = (document.querySelector("p") as HTMLElement).innerHTML;
    expect(html.indexOf("rated speed.")).toBeLessThan(html.indexOf(crop(1)));
    expect(html.indexOf(crop(1))).toBeLessThan(html.indexOf("A second sentence"));
  });

  it("a picture cited twice, or shared by two citations, is shown once — at its first citing sentence", () => {
    show(
      <AnswerView
        markdown={"First mention [1].\n\n- again [1]\n- the description [2]"}
        citations={CITES}
        pictures={[pic(1), pic(2, { url: crop(1) })]}
      />,
    );
    expect(srcs()).toEqual([crop(1)]);
    expect(document.querySelector("li [data-after-cites]")).toBeNull();
    expect(document.querySelector("p [data-after-cites]")).toBeTruthy();
  });

  it("a list item carries its own picture", () => {
    show(
      <AnswerView
        markdown={"- rated pressure [1]\n- rated flow [2]"}
        citations={CITES}
        pictures={[pic(2)]}
      />,
    );
    const items = screen.getAllByRole("listitem");
    expect(within(items[0]).queryByRole("img")).toBeNull();
    expect(within(items[1]).getByRole("img").getAttribute("src")).toBe(crop(2));
  });

  it("a tension callout between segments never repeats a picture already shown", () => {
    const md =
      "Rated 5 MPa [1].\n\n> ⚖ **Conflicting sources:** pressure\n> - [[claim:c-1]]\n> - [[claim:c-2]]\n\nAgain [1].";
    show(<AnswerView markdown={md} citations={CITES} pictures={[pic(1)]} />);
    expect(srcs()).toEqual([crop(1)]);
  });

  it("an older answer (citations not stored) and an answer without pictures show none", () => {
    show(<AnswerView markdown={"Claim [1]."} citations={null} pictures={[pic(1)]} />);
    expect(imgs()).toEqual([]);
    cleanup();
    show(<AnswerView markdown={"Claim [1]."} citations={CITES} />);
    expect(imgs()).toEqual([]);
    expect(document.querySelector("[data-after-cites]")).toBeNull();
  });

  it("is small, lazy and opens enlarged with links to the picture and the full page", () => {
    show(
      <AnswerView
        markdown={"Rated [1]. Flow [2]."}
        citations={CITES}
        pictures={[pic(1, { page_url: `/derived/pages/${SHA}/0001.png` }), pic(2)]}
      />,
    );
    const [first] = imgs();
    expect(first.getAttribute("loading")).toBe("lazy");
    fireEvent.click(screen.getByRole("button", { name: /Enlarge picture cited as source 1/ }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("img").getAttribute("src")).toBe(crop(1));
    expect(
      within(dialog)
        .getByRole("link", { name: /Open picture/ })
        .getAttribute("href"),
    ).toBe(crop(1));
    expect(
      within(dialog)
        .getByRole("link", { name: /Open full page/ })
        .getAttribute("href"),
    ).toBe(`/derived/pages/${SHA}/0001.png`);
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    fireEvent.click(screen.getByRole("button", { name: /Enlarge picture cited as source 2/ }));
    expect(
      within(screen.getByRole("dialog")).queryByRole("link", { name: /Open full page/ }),
    ).toBeNull();
  });

  it("the alt text is the figure's own label, else where the picture is from — never invented", () => {
    show(
      <AnswerView
        markdown={"Rated [1]. Flow [2]."}
        citations={[cite(1, "Pump Manual"), cite(2, "Fan Manual")]}
        pictures={[pic(1, { label: "Figure 3. Pump curve" }), pic(2, { page: 4 })]}
      />,
    );
    expect(imgs().map((i) => i.getAttribute("alt"))).toEqual([
      "Figure 3. Pump curve",
      "Picture from Fan Manual, page 4",
    ]);
    expect(pictureAlt(pic(5), null)).toBe("Cited picture, page 1");
  });

  it("under Hide citations the pictures stay and only their number badge goes (D-1856, review L-5)", () => {
    const md = "The pump is rated 5 MPa [1]. The flow is 120 m3/h [2].";
    show(<AnswerView markdown={md} citations={CITES} pictures={[pic(1), pic(2)]} />);
    expect(srcs()).toEqual([crop(1), crop(2)]);
    const badges = () =>
      Array.from(document.querySelectorAll("[data-picture-number]")).map((b) => b.textContent);
    expect(badges()).toEqual(["1", "2"]);
    cleanup();
    show(<AnswerView markdown={md} citations={CITES} pictures={[pic(1), pic(2)]} hideCitations />);
    // the pictures are answer content: still there, still under their sentences, still enlargeable
    expect(srcs()).toEqual([crop(1), crop(2)]);
    expect(document.querySelectorAll("p [data-after-cites]").length).toBe(2);
    expect(screen.getAllByRole("button", { name: /Enlarge picture cited as source/ }).length).toBe(
      2,
    );
    // the number badge repeats a mark the reader chose to hide: gone
    expect(badges()).toEqual([]);
  });

  it("a picture that fails to load is not shown at all", () => {
    show(<AnswerView markdown={"Rated [1]."} citations={CITES} pictures={[pic(1)]} />);
    fireEvent.error(imgs()[0]);
    expect(imgs()).toEqual([]);
    expect(screen.queryByRole("group", { name: /Picture cited as source 1/ })).toBeNull();
  });
});

describe("cited pictures and the personal store (CONTRACTS C-C 3.1)", () => {
  it("in scope mine only an always-personal /me/store/pages/ picture renders; a corpus URL is dropped", () => {
    show(
      <AnswerView
        markdown={"Mine [1]. Corpus-shaped [2]."}
        citations={CITES}
        pictures={[
          pic(1, { url: mineCrop(1), page_url: `/me/store/pages/${SHA}/0001.png` }),
          pic(2, { url: crop(2) }),
        ]}
      />,
      "mine",
    );
    expect(srcs()).toEqual([mineCrop(1)]);
    fireEvent.click(screen.getByRole("button", { name: /Enlarge picture cited as source 1/ }));
    const hrefs = Array.from(document.querySelectorAll("a")).map((a) => a.getAttribute("href"));
    expect(hrefs.every((h) => (h ?? "").startsWith("/me/store/pages/"))).toBe(true);
  });

  it("in scope mine a corpus-shaped full-page link is dropped too", () => {
    show(
      <AnswerView
        markdown={"Mine [1]."}
        citations={CITES}
        pictures={[pic(1, { url: mineCrop(1), page_url: `/derived/pages/${SHA}/0001.png` })]}
      />,
      "mine",
    );
    fireEvent.click(screen.getByRole("button", { name: /Enlarge picture cited as source 1/ }));
    expect(screen.queryByRole("link", { name: /Open full page/ })).toBeNull();
  });
});

describe("pictureItems (the hook AnswerView gives Markdown)", () => {
  it("returns only delivered citations' pictures, keyed by URL, skipping what an earlier segment placed", () => {
    const items = pictureItems([pic(1), pic(2), pic(7)], [cite(1), cite(2)], new Set([crop(2)]));
    expect(items).toBeDefined();
    expect(items?.([1, 2, 7]).map((it) => it.key)).toEqual([crop(1)]);
    expect(pictureItems([], CITES)).toBeUndefined();
    expect(pictureItems([pic(1)], null)).toBeUndefined();
    expect(pictureItems([pic(9)], CITES)).toBeUndefined();
  });
});
