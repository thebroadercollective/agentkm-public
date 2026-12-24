// Session 141b lane L-UI (Farsi DESIGN §2.10 items 1, 3, 6, 8): the Ask widgets' direction, the fa strings
// (NEEDS NATIVE CHECK) and the pinned chrome locale.
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";

import { LanguageDirections, directionMap } from "../../components/bidi";
import { CHROME_LOCALE, formatChromeDateTime } from "../../components/chromeLocale";
import type { Turn } from "../askReducer";
import { EXAMPLE_PROMPTS, visibleExamples } from "../Ask";
import { AnswerTurn } from "./AnswerTurn";
import { Composer } from "./Composer";
import { ASK_TRANSLATIONS, PlaceholderCycle, cycleLanguages } from "./PlaceholderCycle";
import { COVERAGE_HEADS, splitCoverage } from "./answerText";

afterEach(cleanup);

const dirs = directionMap([
  { code: "fa", direction: "rtl" },
  { code: "en", direction: "ltr" },
]);

function turn(over: Partial<Turn> = {}): Turn {
  return {
    query: "اسناد چه می‌گویند؟",
    traceId: null,
    markdown: "پاسخ.",
    status: "confirmed",
    citations: [],
    citationsReason: "delivered",
    postCheck: null,
    coverage: null,
    answerLanguage: "fa",
    createdAt: "2026-11-07T12:00:00Z",
    origin: "stored",
    ...over,
  } as Turn;
}

const renderTurn = (t: Turn) =>
  render(
    <MemoryRouter>
      <LanguageDirections.Provider value={dirs}>
        <AnswerTurn
          turn={t}
          activeCiteId={null}
          hoverCiteId={null}
          hideCitations={false}
          onToggleHide={() => {}}
          onCiteClick={() => {}}
          onCiteHover={() => {}}
          citeLabel={() => undefined}
        />
      </LanguageDirections.Provider>
    </MemoryRouter>,
  );

describe("AnswerTurn direction", () => {
  it("the question heading is dir=auto and the answer root carries lang + dir from the answer language", () => {
    const { container } = renderTurn(turn());
    expect(screen.getByRole("heading", { level: 2 }).getAttribute("dir")).toBe("auto");
    const root = container.querySelector("[lang='fa']") as HTMLElement;
    expect(root).toBeTruthy();
    expect(root.getAttribute("dir")).toBe("rtl");
  });

  it("the answered-at time is formatted in the pinned chrome locale (en), never the browser's", () => {
    renderTurn(turn());
    const expected = formatChromeDateTime("2026-11-07T12:00:00Z");
    expect(expected).toBe(
      new Date("2026-11-07T12:00:00Z").toLocaleString("en", {
        dateStyle: "medium",
        timeStyle: "short",
      }),
    );
    expect(
      screen.getByText(new RegExp(expected!.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))),
    ).toBeTruthy();
  });
});

describe("coverage line direction (review r1 F2)", () => {
  it("the coverage note carries dir from the answer language", () => {
    const head = COVERAGE_HEADS.find((h) => /[؀-ۿ]/.test(h))!;
    const { container } = renderTurn(
      turn({ markdown: `پاسخ.\n\n> ℹ ${head} ۲ سند`, postCheck: { coverage: {} } }),
    );
    const span = Array.from(container.querySelectorAll("span")).find((e) =>
      e.textContent?.startsWith(head),
    ) as HTMLElement;
    expect(span).toBeTruthy();
    expect(span.getAttribute("dir")).toBe("rtl");
  });
});

// Session 142 lane fa-ui (OI-860): a consolidated Farsi turn ends with the fa conversation-coverage line.
describe("the fa conversation-coverage line (OI-860)", () => {
  const line =
    "پوشش گفت\u200cوگو: این جمع\u200cبندی به 2 منبع از 4 منبع ذکرشده در گفت\u200cوگو استناد می\u200cکند.";

  it("is split off a consolidated fa turn and its note carries dir=rtl", () => {
    const { container } = renderTurn(
      turn({ markdown: `پاسخ.\n\n> ℹ ${line}`, postCheck: { consolidated: true, ok: true } }),
    );
    const span = Array.from(container.querySelectorAll("span")).find(
      (e) => e.textContent === line,
    ) as HTMLElement;
    expect(span).toBeTruthy();
    expect(span.getAttribute("dir")).toBe("rtl");
    // the line is not left in the answer prose
    const prose = container.querySelector("[lang='fa']") as HTMLElement;
    expect(prose.textContent).not.toContain("پوشش گفت");
  });

  it("the two fa heads are both in the mirror, the answer head first", () => {
    const rtl = COVERAGE_HEADS.filter((h) => /[؀-ۿ]/.test(h));
    expect(rtl).toEqual(["پوشش:", "پوشش گفت\u200cوگو:"]);
  });
});

describe("chrome locale", () => {
  it("is pinned to en", () => {
    expect(CHROME_LOCALE).toBe("en");
    expect(formatChromeDateTime("not a date")).toBeNull();
    expect(formatChromeDateTime(null)).toBeNull();
  });

  it("no source file formats dates/numbers in the browser's locale", () => {
    // vitest runs from frontend/ (npm test); jsdom's import.meta.url is not a file: URL.
    const root = join(process.cwd(), "src");
    const files = (readdirSync(root, { recursive: true }) as string[]).filter(
      (f) => /\.tsx?$/.test(f) && !/\.test\./.test(f),
    );
    expect(files.length).toBeGreaterThan(50);
    const offenders = files.filter((f) =>
      /toLocale(?:Date|Time)?String\((?:undefined|\)|\{)/.test(readFileSync(join(root, f), "utf8")),
    );
    expect(offenders).toEqual([]);
  });
});

describe("Composer (dir=auto)", () => {
  it("the question field is dir=auto", () => {
    render(
      <Composer
        value=""
        onChange={() => {}}
        onSubmit={() => {}}
        language="auto"
        onLanguageChange={() => {}}
        languages={null}
        busy={false}
        placement="hero"
      />,
    );
    expect(screen.getByRole("textbox", { name: "Ask the corpus" }).getAttribute("dir")).toBe(
      "auto",
    );
  });
});

describe("fa strings (NEEDS NATIVE CHECK)", () => {
  it("the placeholder has a fa phrase, cycled only when fa is a supported language", () => {
    expect(ASK_TRANSLATIONS.fa).toBeTruthy();
    // Strings review F4 (D-22): the corpus has one name, the words of the empty answer, never "پیکره" (a statue).
    expect(ASK_TRANSLATIONS.fa).toContain("مجموعه اسناد");
    expect(ASK_TRANSLATIONS.fa).not.toContain("پیکره");
    expect(cycleLanguages(["en", "ru", "fa"])).toEqual(["ru", "fa"]);
    expect(cycleLanguages(null)).not.toContain("fa");
  });

  it("the cycling translation is dir=auto", () => {
    render(<PlaceholderCycle languages={["fa"]} visible />);
    const span = screen.getByTestId("ask-placeholder").querySelector("[data-lang]")!;
    expect(span.getAttribute("lang")).toBe("fa");
    expect(span.getAttribute("dir")).toBe("auto");
    expect(span.textContent).toBe(ASK_TRANSLATIONS.fa);
  });

  it("a fa example prompt exists and shows only when fa is a supported answer language", () => {
    const fa = EXAMPLE_PROMPTS.find((p) => p.lang === "fa");
    expect(fa).toBeTruthy();
    expect(visibleExamples(null).map((p) => p.lang)).toEqual(["en", "ru", "zh", "es"]);
    expect(visibleExamples(["en", "ru", "zh"]).map((p) => p.lang)).toEqual([
      "en",
      "ru",
      "zh",
      "es",
    ]);
    expect(visibleExamples(["en", "fa"]).map((p) => p.lang)).toContain("fa");
  });

  it("the coverage-head mirror carries the fa head and splits a fa coverage line", () => {
    const head = COVERAGE_HEADS.find((h) => /[؀-ۿ]/.test(h));
    expect(head).toBeTruthy();
    const md = `پاسخ [1].\n\n> ℹ ${head} ۲ سند`;
    expect(splitCoverage(md, undefined)).toEqual({ body: "پاسخ [1].", coverage: `${head} ۲ سند` });
  });
});
