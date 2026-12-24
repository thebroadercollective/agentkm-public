import { describe, expect, it } from "vitest";

import { clampWords, countWords } from "./words";

const words = (n: number) => Array.from({ length: n }, (_, i) => `w${i + 1}`).join(" ");

describe("countWords", () => {
  it("counts runs of non-whitespace", () => {
    expect(countWords("")).toBe(0);
    expect(countWords("   ")).toBe(0);
    expect(countWords(" one  two\nthree\tfour ")).toBe(4);
    expect(countWords("Модель лучше")).toBe(2);
  });
});

describe("clampWords", () => {
  it("leaves 100 words untouched, trailing space included", () => {
    expect(clampWords(words(100))).toBe(words(100));
    expect(clampWords(`${words(100)} `)).toBe(`${words(100)} `);
  });
  it("cuts a 101st word", () => {
    const out = clampWords(`${words(100)} extra`);
    expect(countWords(out)).toBe(100);
    expect(out).toBe(words(100));
  });
  it("cuts a long paste to 100 words", () => {
    expect(countWords(clampWords(words(250)))).toBe(100);
  });
});
