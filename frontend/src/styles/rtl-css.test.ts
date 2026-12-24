// Session 141b lane L-UI (Farsi DESIGN §2.10 items 2, 4, 5 and §2.1.7): CSS facts jsdom cannot compute,
// pinned on the stylesheet text.
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

/** A stylesheet's TEXT (read from disk: a CSS import in vitest yields the module object, not the source). */
function file(path: string): string {
  // vitest runs from frontend/ (npm test); jsdom's import.meta.url is not a file: URL.
  return readFileSync(join(process.cwd(), "src", path), "utf8");
}

/** The stylesheets of content that can be right to left (quote bars, rails, lists, tables). */
const CONTENT = [
  "components/Markdown.module.css",
  "components/AnswerView.module.css",
  "components/TensionCallout.module.css",
  "components/SourcePassageModal.module.css",
  "components/SourcesDrawer.module.css",
  "components/CitationRail.module.css",
  "components/DocName.module.css",
  "views/pages/EntityView.module.css",
];

const PHYSICAL =
  /(?:^|[\s;{])(?:(?:margin|padding|border)-(?:left|right)\b|text-align:\s*(?:left|right)\b|(?:left|right):)/m;

describe("logical CSS properties in content stylesheets (item 5)", () => {
  it.each(CONTENT)("%s uses no physical left/right property", (path) => {
    const body = file(path).replace(/\/\*[\s\S]*?\*\//g, "");
    expect(body.match(PHYSICAL)?.[0] ?? null).toBeNull();
  });
});

// Review r1 F4: a border-radius SHORTHAND with differing corners is physical (top-left/top-right/...): in an rtl
// block its rounded corners land on the wrong side. Logical corner longhands (border-start-end-radius ...) pass.
const PHYSICAL_RADIUS =
  /(?:^|[\s;{])(?:border-(?:top|bottom)-(?:left|right)-radius\b|border-radius:\s*[^\s;}]+\s+[^\s;}])/m;

describe("logical corner radii in content stylesheets (review r1 F4)", () => {
  it.each(CONTENT)("%s uses no physical multi-value border-radius", (path) => {
    const body = file(path).replace(/\/\*[\s\S]*?\*\//g, "");
    expect(body.match(PHYSICAL_RADIUS)?.[0] ?? null).toBeNull();
  });
});

describe("bidi rules", () => {
  it("the citation group is a bidi isolate (item 4)", () => {
    expect(file("components/Markdown.module.css")).toMatch(
      /\.citeGroup\s*\{[^}]*unicode-bidi:\s*isolate/,
    );
  });

  it("answer, passage and quote blocks render unicode-bidi: plaintext outside a known-ltr container (§2.1.7)", () => {
    expect(file("components/AnswerView.module.css")).toMatch(/unicode-bidi:\s*plaintext/);
    expect(file("components/CitationRail.module.css")).toMatch(
      /\.excerpt:not\(\[dir="ltr"\]\)[^{]*\{[^}]*unicode-bidi:\s*plaintext/,
    );
    const modal = file("components/SourcePassageModal.module.css");
    expect(modal).toMatch(/\.passage:not\(\[dir="ltr"\]\)[^{]*\{[^}]*unicode-bidi:\s*plaintext/);
    expect(modal).toMatch(/\.quote:not\(\[dir="ltr"\]\)[^{]*\{[^}]*unicode-bidi:\s*plaintext/);
  });
});

describe("Arabic-capable font stacks (item 2)", () => {
  const tokens = file("styles/tokens.css");
  const stack = (name: string) => new RegExp(`--${name}:([^;]+);`).exec(tokens)?.[1] ?? "";

  it.each(["font-sans", "font-serif"])(
    "--%s names Vazirmatn after its Latin face (Latin rendering unchanged)",
    (name) => {
      const s = stack(name);
      expect(s).toMatch(/"Vazirmatn"/);
      const latin = name === "font-sans" ? '"IBM Plex Sans"' : '"Source Serif 4"';
      expect(s.indexOf(latin)).toBeGreaterThanOrEqual(0);
      expect(s.indexOf(latin)).toBeLessThan(s.indexOf('"Vazirmatn"'));
    },
  );
});
