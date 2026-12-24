// Session 142 lane fa-ui (plan lane C8; FA-30, owner ruling R-142-23): the Vazirmatn web font is BUNDLED, so Persian
// renders the same on every user's machine instead of in whatever Arabic font that machine has. CSS facts jsdom
// cannot compute are pinned on the stylesheet text, the lock file and the installed package (the pattern of
// rtl-css.test.ts).
//
// What is pinned: the three Vazirmatn faces (the weights of the sans stack) exist, arabic subset only, each limited
// by unicode-range to Arabic script; the faces that were bundled before are unchanged byte for byte; nothing is
// fetched from the internet at runtime (NFR-1); the dependency is one exact version; and the committed stylesheet is
// what the generator writes.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, openSync, readFileSync, readSync, closeSync } from "node:fs";
import { join } from "node:path";

import * as prettier from "prettier";
import { describe, expect, it } from "vitest";

// vitest runs from frontend/ (npm test); jsdom's import.meta.url is not a file: URL.
const ROOT = process.cwd();
const read = (path: string) => readFileSync(join(ROOT, path), "utf8");

const FONTS = read("src/styles/fonts.css");
const WEIGHTS = ["400", "500", "600"] as const;
const PACKAGE = "@fontsource/vazirmatn";
const VERSION = "5.3.0";

/** The @font-face block that follows the generator's tag comment, or "" when the tag is absent. */
function block(tag: string): string {
  const at = FONTS.indexOf(`/* ${tag} */`);
  if (at < 0) return "";
  const end = FONTS.indexOf("}", at);
  return FONTS.slice(at, end + 1);
}

/** The inclusive code-point ranges of a block's unicode-range descriptor. */
function ranges(css: string): [number, number][] {
  const m = /unicode-range:\s*([^;]+);/.exec(css);
  if (!m) return [];
  return m[1]!
    .split(",")
    .map((r) => r.trim().replace(/^U\+/i, ""))
    .map((r) => {
      const [lo, hi] = r.split("-");
      return [parseInt(lo!, 16), parseInt(hi ?? lo!, 16)] as [number, number];
    });
}

const covers = (rs: [number, number][], cp: number) => rs.some(([lo, hi]) => lo <= cp && cp <= hi);

describe("the bundled Vazirmatn faces (FA-30)", () => {
  it.each(WEIGHTS)("weight %s: one arabic-subset face, woff2 from the installed package", (w) => {
    const b = block(`vazirmatn-arabic-${w}-normal`);
    expect(b).not.toBe("");
    expect(b).toMatch(/font-family:\s*"Vazirmatn";/);
    expect(b).toMatch(/font-style:\s*normal;/);
    expect(b).toMatch(/font-display:\s*swap;/);
    expect(b).toMatch(new RegExp(`font-weight:\\s*${w};`));
    const src = /src:\s*url\("([^"]+)"\)\s*format\("woff2"\);/.exec(b);
    expect(src?.[1]).toBe(`${PACKAGE}/files/vazirmatn-arabic-${w}-normal.woff2`);
    // woff2 only: no woff fallback, no second source
    expect(b.match(/url\(/g)).toHaveLength(1);
  });

  it.each(WEIGHTS)("weight %s: the file is in node_modules and is a woff2", (w) => {
    const file = join(ROOT, "node_modules", PACKAGE, "files", `vazirmatn-arabic-${w}-normal.woff2`);
    expect(existsSync(file)).toBe(true);
    const fd = openSync(file, "r");
    const magic = Buffer.alloc(4);
    readSync(fd, magic, 0, 4, 0);
    closeSync(fd);
    expect(magic.toString("latin1")).toBe("wOF2");
  });

  it.each(WEIGHTS)("weight %s: the face serves Persian text and nothing Latin or Cyrillic", (w) => {
    const rs = ranges(block(`vazirmatn-arabic-${w}-normal`));
    expect(rs.length).toBeGreaterThan(0);
    // the Persian letters Arabic lacks (پ چ ژ گ), Persian yeh and kaf, a basic letter, the Persian digits,
    // the Arabic comma / semicolon / question mark, and the half-space (U+200C) Persian spelling needs
    const persian = [
      0x067e, 0x0686, 0x0698, 0x06af, 0x06cc, 0x06a9, 0x0627, 0x06f0, 0x06f9, 0x060c, 0x061b,
      0x061f, 0x200c,
    ];
    for (const cp of persian)
      expect([cp.toString(16), covers(rs, cp)]).toEqual([cp.toString(16), true]);
    // Latin and Cyrillic letters and the ASCII digits stay with IBM Plex / Source Serif: a face named in the stack
    // AFTER them could not take them anyway, and the range makes sure the file is never fetched for them
    for (const cp of [0x41, 0x7a, 0x30, 0x39, 0x042f, 0x00e9, 0x4e2d]) {
      expect([cp.toString(16), covers(rs, cp)]).toEqual([cp.toString(16), false]);
    }
  });

  it("only the arabic subset of Vazirmatn is bundled, and only at the three weights", () => {
    const tags = Array.from(FONTS.matchAll(/\/\* (vazirmatn-[a-z0-9-]+) \*\//g), (m) => m[1]);
    expect(tags).toEqual(WEIGHTS.map((w) => `vazirmatn-arabic-${w}-normal`));
    const faces = FONTS.match(/font-family:\s*"Vazirmatn";/g) ?? [];
    expect(faces).toHaveLength(WEIGHTS.length);
  });
});

describe("the faces bundled before (Latin and Cyrillic rendering unchanged)", () => {
  it("the 28 earlier @font-face blocks are unchanged byte for byte", () => {
    // sha256 of fonts.css at the lane's fork point (36f4c9dc1) from its first block tag to its end, trimmed —
    // recorded in eval/reports/session-142/lanes/fa-ui/font/00-forkpoint-fonts-css-blocks.txt.
    const start = FONTS.indexOf("/* ibm-plex-sans-latin-400-normal */");
    const stop = FONTS.indexOf("/* vazirmatn-");
    expect(start).toBeGreaterThan(0);
    expect(stop).toBeGreaterThan(start);
    const earlier = FONTS.slice(start, stop).trimEnd();
    expect(earlier.split("@font-face").length - 1).toBe(28);
    expect(createHash("sha256").update(earlier, "utf8").digest("hex")).toBe(
      "eb46fc666309103f4698602eefff6a152a7fcf4876d686048c2e4cd5842f7e95",
    );
  });

  it("the Vazirmatn faces come last", () => {
    const lastTag = Array.from(
      FONTS.matchAll(/\/\* ([a-z0-9-]+-normal|[a-z0-9-]+-italic) \*\//g),
    ).pop();
    expect(lastTag?.[1]).toBe("vazirmatn-arabic-600-normal");
  });
});

describe("locality (NFR-1): nothing is fetched from the internet at runtime", () => {
  it("every font source is a package path that the build resolves from node_modules", () => {
    const urls = Array.from(FONTS.matchAll(/url\(\s*"?([^")]+)"?\s*\)/g), (m) => m[1]!);
    expect(urls).toHaveLength(31);
    for (const u of urls) {
      expect(u).toMatch(/^@fontsource\/[a-z0-9-]+\/files\/[a-z0-9-]+\.woff2$/);
      expect(existsSync(join(ROOT, "node_modules", u))).toBe(true);
    }
    expect(FONTS).not.toMatch(/https?:|\/\/fonts\.|@import/);
  });

  it("the stylesheet is the one the app loads", () => {
    expect(read("src/index.css")).toMatch(/@import\s+"\.\/styles\/fonts\.css";/);
  });
});

describe("the dependency (one package, one exact version)", () => {
  const pkg = JSON.parse(read("package.json")) as { dependencies: Record<string, string> };
  const lock = JSON.parse(read("package-lock.json")) as {
    packages: Record<string, Record<string, unknown>>;
  };

  it("package.json pins the exact version, like the three other font packages", () => {
    expect(pkg.dependencies[PACKAGE]).toBe(VERSION);
    const fonts = Object.entries(pkg.dependencies).filter(([name]) =>
      name.startsWith("@fontsource/"),
    );
    expect(fonts.map(([name]) => name).sort()).toEqual([
      "@fontsource/ibm-plex-mono",
      "@fontsource/ibm-plex-sans",
      "@fontsource/source-serif-4",
      "@fontsource/vazirmatn",
    ]);
    for (const [name, range] of fonts)
      expect([name, /^\d+\.\d+\.\d+$/.test(range)]).toEqual([name, true]);
  });

  it("the lock file carries it with an integrity hash, from the registry, with no dependency of its own", () => {
    expect(lock.packages[""]!.dependencies).toMatchObject({ [PACKAGE]: VERSION });
    const entry = lock.packages[`node_modules/${PACKAGE}`]!;
    expect(entry).toBeTruthy();
    expect(entry.version).toBe(VERSION);
    expect(entry.resolved).toBe(`https://registry.npmjs.org/${PACKAGE}/-/vazirmatn-${VERSION}.tgz`);
    expect(String(entry.integrity)).toMatch(/^sha512-[A-Za-z0-9+/]+=*$/);
    expect(entry.license).toBe("OFL-1.1");
    for (const key of [
      "dependencies",
      "peerDependencies",
      "optionalDependencies",
      "hasInstallScript",
    ]) {
      expect([key, key in entry]).toEqual([key, false]);
    }
  });

  it("the installed package is that version", () => {
    const installed = JSON.parse(read(`node_modules/${PACKAGE}/package.json`)) as {
      version: string;
      license: string;
    };
    expect(installed.version).toBe(VERSION);
    expect(installed.license).toBe("OFL-1.1");
  });
});

describe("the generator", () => {
  it("scripts/gen-fonts.mjs --stdout, formatted, is the committed stylesheet", async () => {
    const run = spawnSync(process.execPath, ["scripts/gen-fonts.mjs", "--stdout"], {
      cwd: ROOT,
      encoding: "utf8",
    });
    expect(run.status).toBe(0);
    const file = join(ROOT, "src/styles/fonts.css");
    const config = await prettier.resolveConfig(file);
    const formatted = await prettier.format(run.stdout, { ...config, filepath: file });
    expect(formatted).toBe(FONTS);
    // The file on disk after the run is still the one read at import (review r2, F2): a --stdout that
    // also wrote the file would leave the generator's unformatted output there.
    expect(read("src/styles/fonts.css")).toBe(FONTS);
  });

  it("--stdout writes no file", () => {
    const run = spawnSync(process.execPath, ["scripts/gen-fonts.mjs", "--stdout"], {
      cwd: ROOT,
      encoding: "utf8",
    });
    expect(run.status).toBe(0);
    // Compared with FONTS, read at import before any generator run of this file, not with a hash taken
    // after the previous test's run (review r2, F2: that hash could already be of a rewritten file).
    expect(read("src/styles/fonts.css")).toBe(FONTS);
  });
});
