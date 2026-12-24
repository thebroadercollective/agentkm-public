// Right-to-left helpers (session 141b lane L-UI, Farsi DESIGN §2.10 / §2.1.7).
//
// The frontend keeps NO list of right-to-left languages: the direction of a language comes only from the
// `direction` field of GET /ask/languages (the registry's LanguageSpec.direction, F-5). An unknown code is
// never guessed as rtl or ltr; it renders `dir="auto"`, which lets the browser read the first strong
// character. The helpers never change text: code-point offsets used for highlighting stay exact.
import { createContext, useContext } from "react";

export type Direction = "ltr" | "rtl";
export type DirAttr = Direction | "auto";

/** The registry direction of each supported language, keyed by lower-case primary subtag. */
export type DirectionMap = ReadonlyMap<string, Direction>;

const EMPTY: DirectionMap = new Map();

function primary(code: string): string {
  return code.split(/[-_]/)[0].toLowerCase();
}

/** Build the map from GET /ask/languages rows. A row without a valid `direction` is left out (unknown). */
export function directionMap(
  languages: readonly { code: string; direction?: string | null }[] | null | undefined,
): DirectionMap {
  if (!languages) return EMPTY;
  const out = new Map<string, Direction>();
  for (const l of languages) {
    if (l.direction === "rtl" || l.direction === "ltr") out.set(primary(l.code), l.direction);
  }
  return out;
}

/** True only when the registry says the language is written right to left. */
export function isRtl(code: string | null | undefined, dirs: DirectionMap): boolean {
  return !!code && dirs.get(primary(code)) === "rtl";
}

/** The `dir` attribute for content in language `code`: the registry direction, else "auto". */
export function dirFor(code: string | null | undefined, dirs: DirectionMap): DirAttr {
  if (!code || code === "und") return "auto";
  return dirs.get(primary(code)) ?? "auto";
}

/** The directions of the supported languages, provided by the Ask page (empty elsewhere: every dir is auto). */
export const LanguageDirections = createContext<DirectionMap>(EMPTY);

/** `dir` for content in language `code`, from the nearest LanguageDirections provider. */
export function useDir(code: string | null | undefined): DirAttr {
  return dirFor(code, useContext(LanguageDirections));
}

// ---- Citation digits -------------------------------------------------------------------------------------
// The backend guarantees ASCII digits in [n] marks (composer instruction + post-check fold, DESIGN §2.7);
// the UI accepts Persian (U+06F0–9) and Arabic-Indic (U+0660–9) digits as well, as defence in depth.

/** Regex source for one citation number (no anchors, no group). */
export const CITE_NUM = "[0-9۰-۹٠-٩]+";
/** Same, first digit non-zero (the copy/strip path's `[1-9]\d*`). */
export const CITE_NUM_NZ = "[1-9۱-۹١-٩][0-9۰-۹٠-٩]*";

/** Persian / Arabic-Indic digits -> ASCII (display and parsing only; content text is never rewritten). */
export function foldDigits(s: string): string {
  return s.replace(/[۰-۹٠-٩]/g, (d) => {
    const c = d.charCodeAt(0);
    return String(c >= 0x06f0 ? c - 0x06f0 : c - 0x0660);
  });
}

/** The citation number inside a matched mark (`[۱۲]` -> 12). */
export function citeNumber(digits: string): number {
  return Number(foldDigits(digits));
}

// ---- Arabic script -----------------------------------------------------------------------------------------

// Script_Extensions, not Script (review r1 F1): tatweel U+0640 is Script=Common and the harakat U+064B-0652 are
// Script=Inherited, but both list Arabic in their extensions, so a <mark> edge never lands beside them. ZWNJ
// (U+200C) and Arabic punctuation (not \p{L}/\p{M}) stay boundaries.
const ARABIC_LETTER = /^(?=\p{Script_Extensions=Arabic})[\p{L}\p{M}]$/u;
const ARABIC_ANY = /(?=\p{Script_Extensions=Arabic})[\p{L}\p{M}]/u;

/** True when the text carries at least one Arabic-script letter. */
export function hasArabicScript(text: string): boolean {
  return ARABIC_ANY.test(text);
}

function joins(a: string | undefined, b: string | undefined): boolean {
  return a !== undefined && b !== undefined && ARABIC_LETTER.test(a) && ARABIC_LETTER.test(b);
}

/**
 * Display-only highlight snapping: widen a [start, end) code-point span so neither edge falls between two
 * Arabic-script letters (a <mark> there would break the joined letter pair). ZWNJ, spaces and punctuation are
 * boundaries. Text in any other script is returned unchanged, so LTR highlighting is identical.
 */
export function snapHighlight(
  cps: readonly string[],
  start: number,
  end: number,
): [number, number] {
  if (end <= start) return [start, end];
  let s = start;
  let e = end;
  while (s > 0 && joins(cps[s - 1], cps[s])) s -= 1;
  while (e < cps.length && joins(cps[e - 1], cps[e])) e += 1;
  return [s, e];
}
