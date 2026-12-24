import { describe, expect, it } from "vitest";

import {
  CITE_NUM,
  directionMap,
  dirFor,
  foldDigits,
  hasArabicScript,
  isRtl,
  snapHighlight,
} from "./bidi";

const LANGS = [
  { code: "en", name: "English", native: "English", direction: "ltr" as const },
  { code: "ru", name: "Russian", native: "Русский", direction: "ltr" as const },
  { code: "fa", name: "Persian", native: "فارسی", direction: "rtl" as const },
];

describe("isRtl / dirFor (fed by GET /ask/languages direction, no frontend list)", () => {
  const dirs = directionMap(LANGS);

  it("reads rtl from the registry's direction field", () => {
    expect(isRtl("fa", dirs)).toBe(true);
    expect(isRtl("en", dirs)).toBe(false);
    expect(dirFor("fa", dirs)).toBe("rtl");
    expect(dirFor("ru", dirs)).toBe("ltr");
  });

  it("matches on the primary subtag, case-insensitively", () => {
    expect(isRtl("FA-IR", dirs)).toBe(true);
    expect(dirFor("en-GB", dirs)).toBe("ltr");
  });

  it("an unknown or missing code is never guessed: dir auto, not rtl", () => {
    expect(isRtl("ar", dirs)).toBe(false);
    expect(dirFor("ar", dirs)).toBe("auto");
    expect(dirFor(null, dirs)).toBe("auto");
    expect(dirFor("und", dirs)).toBe("auto");
    expect(dirFor("fa", directionMap(null))).toBe("auto");
  });

  it("a pre-direction backend row (no direction field) is unknown, not ltr", () => {
    const old = directionMap([{ code: "fa" }]);
    expect(dirFor("fa", old)).toBe("auto");
  });
});

describe("citation digits", () => {
  it("folds Persian and Arabic-Indic digits to ASCII", () => {
    expect(foldDigits("۱۲")).toBe("12");
    expect(foldDigits("١٠")).toBe("10");
    expect(foldDigits("7")).toBe("7");
  });

  it("CITE_NUM accepts ASCII, Persian and Arabic-Indic digits", () => {
    const re = new RegExp(`^\\[(${CITE_NUM})\\]$`);
    expect(re.test("[12]")).toBe(true);
    expect(re.test("[۱۲]")).toBe(true);
    expect(re.test("[٣]")).toBe(true);
    expect(re.test("[a]")).toBe(false);
  });
});

describe("hasArabicScript", () => {
  it("detects Arabic-script letters only", () => {
    expect(hasArabicScript("تهران")).toBe(true);
    expect(hasArabicScript("Tehran")).toBe(false);
    expect(hasArabicScript("Москва")).toBe(false);
  });
});

describe("snapHighlight (a <mark> never splits a joined Arabic-script letter pair)", () => {
  const cps = (s: string) => Array.from(s);

  it("is the identity on Latin / Cyrillic text", () => {
    const t = cps("hello world");
    expect(snapHighlight(t, 2, 8)).toEqual([2, 8]);
    expect(snapHighlight(cps("привет мир"), 1, 3)).toEqual([1, 3]);
  });

  it("widens an edge that falls inside an Arabic word to the word boundary", () => {
    // "سلام دنیا": start inside the first word (index 2), end inside the second (index 7).
    const t = cps("سلام دنیا");
    expect(snapHighlight(t, 2, 7)).toEqual([0, 9]);
  });

  it("treats ZWNJ as a boundary (no joined pair across it)", () => {
    // "می‌خواهم": the span starting right after the ZWNJ is already on a boundary.
    const t = cps("می‌خواهم");
    expect(snapHighlight(t, 3, t.length)).toEqual([3, t.length]);
  });

  it("treats tatweel (Script=Common) as part of the joined word (review r1 F1)", () => {
    // "بـسم": the edge after the tatweel (index 2) is inside the joined word.
    const t = cps("\u0628\u0640\u0633\u0645");
    expect(snapHighlight(t, 2, 4)).toEqual([0, 4]);
  });

  it("never splits a base letter from its harakat (Script=Inherited) (review r1 F1)", () => {
    // "مَرد": the edge between م and its fatha (index 1).
    const t = cps("\u0645\u064e\u0631\u062f");
    expect(snapHighlight(t, 1, 4)).toEqual([0, 4]);
  });

  it("keeps the Arabic comma a boundary", () => {
    const t = cps("\u0633\u0644\u0627\u0645\u060c\u062f\u0646\u06cc\u0627");
    expect(snapHighlight(t, 5, 9)).toEqual([5, 9]);
  });

  it("keeps an already-aligned span and a degenerate span unchanged", () => {
    const t = cps("سلام دنیا");
    expect(snapHighlight(t, 5, 9)).toEqual([5, 9]);
    expect(snapHighlight(t, 3, 3)).toEqual([3, 3]);
  });
});
