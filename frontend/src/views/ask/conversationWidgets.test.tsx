// Session 141 lane UISHELL row 3: the conversation page's pieces — reading text, rail grouping, the turn hash,
// the ReadingChip and the grouped sources rail.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn(), chunkView: vi.fn().mockReturnValue(new Promise(() => {})) };
});

import type { AskInterpretation, Citation } from "../../api/types";
import type { ConvSource, ConvTurn } from "../askReducer";
import { ConversationSources } from "./ConversationSources";
import { ReadingChip } from "./ReadingChip";
import {
  RESHAPE_TEXT,
  conversationPath,
  parseTurnHash,
  railGroups,
  readingOf,
} from "./conversationModel";

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const R = (over: Partial<AskInterpretation> = {}): AskInterpretation => ({
  kind: "new_aspect",
  standalone_query: "pump P-1 warranty terms",
  focus_cites: [],
  focus_turn: null,
  correction: false,
  degraded: false,
  ...over,
});

const cite = (n: number): Citation => ({
  cite_id: n,
  kind: "chunk",
  ref_id: `chunk-${n}`,
  title: `Doc ${n}`,
  page_kind: null,
  source_type: "techdoc",
  language: "en",
  page: 1,
  visual: false,
});

const src = (n: number): ConvSource => ({
  citeN: n,
  citation: cite(n),
  available: true,
  firstTraceId: null,
});

const turn = (turnIndex: number, markdown: string, over: Partial<ConvTurn> = {}): ConvTurn => ({
  traceId: `t-${turnIndex}`,
  query: "q",
  markdown,
  status: "confirmed",
  citations: [],
  citationsReason: "persisted",
  postCheck: null,
  coverage: null,
  answerLanguage: null,
  createdAt: null,
  origin: "stored",
  turnIndex,
  kind: turnIndex === 0 ? "initial" : "drilldown",
  userText: "q",
  reading: null,
  attempt: 1,
  attempts: 1,
  turnError: null,
  interrupted: false,
  ...over,
});

describe("readingOf (DESIGN §4.1)", () => {
  it("a new aspect / drill-down says what it searched for", () => {
    expect(readingOf(R()).main).toBe("Searching for: pump P-1 warranty terms");
    expect(readingOf(R()).kindLabel).toBe("New aspect");
    expect(readingOf(R({ kind: "drilldown" })).kindLabel).toBe("Drill-down");
  });

  it("a reshape says no new search, whatever the standalone query", () => {
    expect(readingOf(R({ kind: "reshape", standalone_query: "x" })).main).toBe(RESHAPE_TEXT);
    expect(RESHAPE_TEXT).toBe("Reworking the previous answer — no new search");
  });

  it("names the focus sources by global number, and nothing when none were named", () => {
    expect(readingOf(R({ kind: "drilldown", focus_cites: [3, 5] })).focus).toBe(
      "Following up on [3], [5]",
    );
    expect(readingOf(R()).focus).toBeNull();
  });

  it("a degraded or correction reading is said out loud (no silent degradation)", () => {
    expect(readingOf(R({ degraded: true })).notes[0]).toMatch(/searched as a new question/);
    expect(readingOf(R({ correction: true })).notes[0]).toMatch(/correction/);
    expect(readingOf(R()).notes).toEqual([]);
  });
});

describe("railGroups (DESIGN §4.2)", () => {
  const sources = { 1: src(1), 2: src(2), 3: src(3), 4: src(4), 5: src(5) };
  const turns = [turn(0, "A [1][2]."), turn(1, "B [2][3].")];

  it("splits this turn / earlier / in context, in number order", () => {
    const g = railGroups(sources, turns, 1);
    expect(g.thisTurn.map((c) => c.cite_id)).toEqual([2, 3]);
    expect(g.earlier.map((c) => c.cite_id)).toEqual([1]);
    expect(g.inContext.map((c) => c.cite_id)).toEqual([4, 5]);
  });

  it("selecting another turn moves its marks to the first group", () => {
    const g = railGroups(sources, turns, 0);
    expect(g.thisTurn.map((c) => c.cite_id)).toEqual([1, 2]);
    expect(g.earlier.map((c) => c.cite_id)).toEqual([3]);
  });

  it("marks inside code and in the coverage line never count as cited", () => {
    const g = railGroups(
      sources,
      [
        turn(0, "Text `[4]` and [1].\n\n> ℹ Coverage: [5] documents used.", {
          postCheck: { coverage: {} },
        }),
      ],
      0,
    );
    expect(g.thisTurn.map((c) => c.cite_id)).toEqual([1]);
    expect(g.inContext.map((c) => c.cite_id)).toEqual([2, 3, 4, 5]);
  });

  it("a failed turn cites nothing", () => {
    const g = railGroups(sources, [turn(0, "A [1].", { turnError: "boom" })], 0);
    expect(g.thisTurn).toEqual([]);
  });
});

describe("turn hash and paths (DESIGN §4.4)", () => {
  it("parses #t<n> only", () => {
    expect(parseTurnHash("#t3")).toBe(3);
    expect(parseTurnHash("#t0")).toBe(0);
    for (const h of ["", "#", "#t", "#tx", "#3", "t3", "#t3x", null, undefined])
      expect(parseTurnHash(h)).toBeNull();
  });

  it("builds /ask/c/<id>[#t<n>]", () => {
    expect(conversationPath("c 1")).toBe("/ask/c/c%201");
    expect(conversationPath("c1", 2)).toBe("/ask/c/c1#t2");
    expect(conversationPath("c1", null)).toBe("/ask/c/c1");
  });
});

describe("ReadingChip", () => {
  it("shows kind, query and focus, and 'Not what you meant?' calls back", () => {
    const fix = vi.fn();
    render(
      <ReadingChip reading={R({ kind: "drilldown", focus_cites: [3] })} onNotWhatYouMeant={fix} />,
    );
    const chip = screen.getByRole("note", { name: "How this follow-up was read" });
    expect(chip.textContent).toContain("Drill-down");
    expect(chip.textContent).toContain("Searching for: pump P-1 warranty terms");
    expect(chip.textContent).toContain("Following up on [3]");
    fireEvent.click(within(chip).getByRole("button", { name: "Not what you meant?" }));
    expect(fix).toHaveBeenCalledOnce();
  });

  it("has no correction button while the turn runs", () => {
    render(<ReadingChip reading={R()} />);
    expect(screen.queryByRole("button", { name: "Not what you meant?" })).toBeNull();
  });
});

describe("ConversationSources", () => {
  const props = {
    activeCiteId: null,
    activation: 0,
    hoverCiteId: null,
    onSelect: vi.fn(),
    onHover: vi.fn(),
    onJumpToText: vi.fn(),
  };

  it("renders the three groups with global numbers; in-context is collapsed until opened", () => {
    render(
      <MemoryRouter>
        <ConversationSources
          {...props}
          groups={{ thisTurn: [cite(2), cite(3)], earlier: [cite(1)], inContext: [cite(4)] }}
        />
      </MemoryRouter>,
    );
    const thisTurn = screen.getByRole("region", { name: /Cited in this turn/ });
    expect(within(thisTurn).getByText("Doc 2")).toBeTruthy();
    expect(within(thisTurn).getByText("Doc 3")).toBeTruthy();
    expect(
      within(screen.getByRole("region", { name: /Cited earlier/ })).getByText("Doc 1"),
    ).toBeTruthy();
    expect(screen.queryByText("Doc 4")).toBeNull();
    const toggle = screen.getByRole("button", { name: /In context, not cited/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(screen.getByText("Doc 4")).toBeTruthy();
  });

  it("opens the in-context group when its source is selected elsewhere", () => {
    render(
      <MemoryRouter>
        <ConversationSources
          {...props}
          activeCiteId={4}
          groups={{ thisTurn: [cite(1)], earlier: [], inContext: [cite(4)] }}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText("Doc 4")).toBeTruthy();
    expect(screen.queryByRole("region", { name: /Cited earlier/ })).toBeNull();
  });
});
