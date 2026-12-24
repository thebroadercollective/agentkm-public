// Shared markdown renderer (extracted from AnswerView — Wave 6a Task A1a).
// Hand-rolled on purpose (headings, paragraphs, bullet/ordered lists, code
// fences, bold, inline code, [n] citation refs, and — new in this
// extraction — GFM pipe tables). Deliberately no markdown dependency — the
// composer emits concise markdown and this keeps the bundle tiny (plan Task
// 5: "no heavy deps"). `citations`/`onCiteClick` are optional so non-answer
// callers (e.g. a page's stored markdown, which has no [n] citation list)
// can render through the same component.
import { Fragment, type ReactNode } from "react";

import type { Citation } from "../api/types";
import { CITE_NUM, citeNumber } from "./bidi";
import styles from "./Markdown.module.css";

export interface MarkdownProps {
  markdown: string;
  citations?: Citation[];
  onCiteClick?: (citeId: number) => void;
  /** Session 138 L-A: when given, EVERY `[n]` mark outside code is rendered by this function instead of the
   * default chip (return null to keep the mark as plain text). The Ask page uses it for its source marks. */
  renderCite?: (citeId: number, key: string) => ReactNode | null;
  /** Optional label for a clickable marker (default `[n]`); a page uses it to show `[source]`. */
  citeLabel?: (citeId: number) => string;
  /** Lane s147-inlinepics (owner R-147-23): content shown UNDER the sentence that carries these `[n]` marks — the
   * Ask page's cited pictures. Placed at the end of that sentence inside its paragraph or list item (the sentence
   * ends at sentence punctuation after its marks, or with the block), and after the block for a heading or a table.
   * Each item is placed once per render (by its key), at its first mark. Absent = nothing is placed (every other
   * caller renders exactly as before). */
  afterCites?: (citeIds: readonly number[]) => readonly AfterCiteItem[];
  className?: string;
}

/** One item placed under a citing sentence (see `MarkdownProps.afterCites`). */
export interface AfterCiteItem {
  key: string;
  node: ReactNode;
}

/** The placement state of one render: the hook, and the keys already placed. */
interface AfterCtx {
  afterCites: (citeIds: readonly number[]) => readonly AfterCiteItem[];
  placed: Set<string>;
}

/** One inline run (a paragraph, a list item, a heading, a table cell): the marks seen and not yet placed. `inline` =
 * the run may place its items itself (a paragraph or list item); otherwise its block places them after it. */
interface Run {
  ctx: AfterCtx;
  pending: number[];
  inline: boolean;
}

/** Sentence punctuation (Latin, CJK, Arabic-script) that ends the citing sentence. */
const SENTENCE_END = /[.!?…。！？؟]/;
/** A sentence end inside running text: Latin / Arabic-script punctuation, any closing quote or bracket, then a blank
 * or the end; or a CJK full-width terminator (。！？) and any closing quote or bracket, with NO blank needed after it
 * (lane s147-inlinepics review L-2: Chinese and Japanese prose runs on without a space between sentences, so a
 * mid-sentence mark places its picture under its own sentence, never at the end of the paragraph). */
const SENTENCE_END_IN_TEXT = /[.!?…؟]+[)"'”’»]*(?=\s|$)|[。！？]+[」』）】》”’"')]*/;

/** The run's not-yet-placed items for its pending marks (each key once per render), then the run is cleared. */
function takeAfter(run: Run): AfterCiteItem[] {
  if (run.pending.length === 0) return [];
  const items = run.ctx.afterCites(run.pending).filter((it) => !run.ctx.placed.has(it.key));
  for (const it of items) run.ctx.placed.add(it.key);
  run.pending = [];
  return items;
}

/** The items as one block-level span under the sentence (a span: it may sit inside a paragraph). */
function placedSpan(items: AfterCiteItem[], key: string): ReactNode {
  return (
    <span key={key} className={styles.afterCites} data-after-cites="">
      {items.map((it) => (
        <Fragment key={it.key}>{it.node}</Fragment>
      ))}
    </span>
  );
}

const CITE_IN_RUN = new RegExp(`\\[(${CITE_NUM})\\]`, "g");

type CiteRenderer = (n: number, key: string) => ReactNode | null;

/** Logical alignment (Farsi DESIGN §2.10 item 5): `:---` = start, `---:` = end, pixel-identical in LTR. */
type Align = "start" | "center" | "end" | undefined;

/** Punctuation that must stay on the line of the citation mark before it (session 138 lane L-FIX, review M7).
 * Session 141b (Farsi DESIGN §2.10 item 4) adds the Arabic-script ، ؛ ؟ and «. */
const TRAILING_PUNCT = "[.,;:!?…)»«”’\"'。，；：！？、،؛؟]*";

/** Inline pass: **bold**, `code`, and [n] citation chips. A run of adjacent marks plus the punctuation right
 * after it (`Champion [2][3].`) is wrapped in ONE no-wrap span, so a line never breaks between a mark and its
 * full stop (review M7). */
function renderInline(
  text: string,
  cite: CiteRenderer,
  keyPrefix: string,
  run: Run | null = null,
): ReactNode[] {
  const out: ReactNode[] = [];
  let placedAt = 0;
  // Place the run's pending items here (only a run that places inline; a heading / cell run waits for its block).
  const place = () => {
    if (run === null || !run.inline) return;
    const items = takeAfter(run);
    if (items.length > 0) out.push(placedSpan(items, `${keyPrefix}-after-${placedAt++}`));
  };
  // Plain text: with marks pending, the citing sentence ends at the first sentence end inside it.
  const pushText = (t: string) => {
    if (run !== null && run.inline && run.pending.length > 0) {
      const m = SENTENCE_END_IN_TEXT.exec(t);
      if (m) {
        const cut = m.index + m[0].length;
        out.push(t.slice(0, cut));
        place();
        if (cut < t.length) out.push(t.slice(cut));
        return;
      }
    }
    out.push(t);
  };
  // Tokenize on citation runs (+ trailing punctuation), bold and inline code; keep delimiters.
  const re = new RegExp(
    `((?:\\[${CITE_NUM}\\])+)(${TRAILING_PUNCT})|\\*\\*([^*]+)\\*\\*|\`([^\`]+)\``,
    "g",
  );
  let last = 0;
  let m: RegExpExecArray | null;
  let i = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) pushText(text.slice(last, m.index));
    if (m[1] !== undefined) {
      // Persian / Arabic-Indic digits fold to the ASCII cite id (the backend guarantees ASCII; defence in depth).
      const ids = Array.from(m[1].matchAll(CITE_IN_RUN), (x) => citeNumber(x[1]));
      const nodes = ids.map((n, j) => cite(n, `${keyPrefix}-cite-${i}-${j}`));
      if (nodes.every((nd) => nd === null || nd === undefined)) {
        out.push(m[0]); // unknown refs stay plain text
      } else {
        out.push(
          <span key={`${keyPrefix}-cg-${i}`} className={styles.citeGroup}>
            {nodes.map((nd, j) => nd ?? `[${ids[j]}]`)}
            {m[2]}
          </span>,
        );
        if (run !== null) {
          run.pending.push(...ids.filter((_n, j) => nodes[j] !== null && nodes[j] !== undefined));
          // The marks close their sentence ("… [2]." or the run's end): place under it now.
          const rest = text.slice(re.lastIndex);
          if (SENTENCE_END.test(m[2] ?? "") || rest.trim() === "") place();
        }
      }
    } else if (m[3] !== undefined) {
      // Recurse so `**… [n]**` keeps its clickable chip (and inline code inside
      // bold still renders). `[^*]+` forbids nested bold, so this terminates. A mark inside bold joins THIS run's
      // pending marks; they are placed after the bold, never inside it.
      out.push(
        <strong key={`${keyPrefix}-b-${i}`}>
          {renderInline(
            m[3],
            cite,
            `${keyPrefix}-b-${i}`,
            run === null ? null : { ctx: run.ctx, pending: run.pending, inline: false },
          )}
        </strong>,
      );
      // The bold closed the citing sentence ("**… [2].**"): place under it now.
      if (run !== null && SENTENCE_END.test(m[3].trimEnd().slice(-1))) place();
    } else if (m[4] !== undefined) {
      out.push(
        <code key={`${keyPrefix}-c-${i}`} dir="ltr">
          {m[4]}
        </code>,
      );
    }
    last = re.lastIndex;
    i += 1;
  }
  if (last < text.length) pushText(text.slice(last));
  place(); // the block ends the sentence
  return out;
}

/** Splits a `| a | b |` row into trimmed cells, honoring `\|` escapes. */
function splitTableRow(line: string): string[] {
  const body = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  const cells: string[] = [];
  let cur = "";
  for (let i = 0; i < body.length; i++) {
    const ch = body[i];
    if (ch === "\\" && body[i + 1] === "|") {
      cur += "|";
      i += 1;
    } else if (ch === "|") {
      cells.push(cur.trim());
      cur = "";
    } else {
      cur += ch;
    }
  }
  cells.push(cur.trim());
  return cells;
}

function isTableSeparatorRow(line: string): boolean {
  if (line.trim() === "") return false;
  const cells = splitTableRow(line);
  return cells.length > 0 && cells.every((c) => /^:?-+:?$/.test(c));
}

function parseAlign(cell: string): Align {
  const left = cell.startsWith(":");
  const right = cell.endsWith(":");
  if (left && right) return "center";
  if (right) return "end";
  if (left) return "start";
  return undefined;
}

function isTableCandidateRow(line: string): boolean {
  const t = line.trim();
  return t.length > 0 && t.includes("|") && !t.startsWith("```");
}

/** Builds the block-level ReactNodes for one markdown string. Extracted from
 * the component body so a blockquote can recurse into it (see the `>` branch)
 * — bold, inline code, bullets and `[n]`/badge markers inside a quote render
 * through the exact same passes as top-level content. */
function buildBlocks(
  markdown: string,
  cite: CiteRenderer,
  keyPrefix: string,
  ctx: AfterCtx | null = null,
): ReactNode[] {
  const lines = markdown.split("\n");
  const blocks: ReactNode[] = [];
  let para: string[] = [];
  let list: string[] = [];
  let listType: "ul" | "ol" = "ul";
  let quote: string[] = [];
  let code: string[] | null = null;
  let key = 0;
  const kp = (suffix: string) => `${keyPrefix}-${key}-${suffix}`;
  // R-147-23: a paragraph / list item places its items under the citing sentence itself; a heading or a table
  // collects them and they are placed right after that block.
  const inlineRun = (): Run | null => (ctx === null ? null : { ctx, pending: [], inline: true });
  const blockRun = (): Run | null => (ctx === null ? null : { ctx, pending: [], inline: false });
  const placeAfterBlock = (run: Run | null, suffix: string) => {
    if (run === null) return;
    const items = takeAfter(run);
    if (items.length > 0) {
      blocks.push(
        <div key={kp(suffix)} className={styles.afterBlock}>
          {placedSpan(items, `${kp(suffix)}-s`)}
        </div>,
      );
    }
  };

  const flushPara = () => {
    if (para.length === 0) return;
    const text = para.join(" ");
    blocks.push(<p key={kp("p")}>{renderInline(text, cite, kp("p"), inlineRun())}</p>);
    key += 1;
    para = [];
  };
  const flushList = () => {
    if (list.length === 0) return;
    const base = kp("l");
    const ListTag = listType;
    blocks.push(
      <ListTag key={base}>
        {list.map((item, j) => (
          <li key={j}>{renderInline(item, cite, `${base}-${j}`, inlineRun())}</li>
        ))}
      </ListTag>,
    );
    key += 1;
    list = [];
  };
  // A run of consecutive `>`-prefixed lines becomes one <blockquote>. Strip the
  // `> ` prefix and recurse so the quoted content (e.g. render_tensions' `> ⚖
  // **Conflicting sources:** …` / `> - [[claim:…]]` callout on entity/topic
  // PAGES) renders structurally instead of as flat literal `>` text (gate M3).
  const flushQuote = () => {
    if (quote.length === 0) return;
    const inner = quote.map((l) => l.replace(/^\s*>\s?/, "")).join("\n");
    blocks.push(
      <blockquote key={kp("q")} className={styles.blockquote}>
        {buildBlocks(inner, cite, kp("q"), ctx)}
      </blockquote>,
    );
    key += 1;
    quote = [];
  };

  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    const line = raw.replace(/\s+$/, "");
    if (code !== null) {
      if (line.trim().startsWith("```")) {
        blocks.push(
          <pre key={kp("pre")} dir="ltr">
            <code>{code.join("\n")}</code>
          </pre>,
        );
        key += 1;
        code = null;
      } else {
        code.push(raw);
      }
      continue;
    }
    // Blockquote line — accumulate the run (checked before lists/headings so a
    // `> - …` bullet stays INSIDE the quote rather than opening a top-level list).
    if (/^\s*>/.test(line)) {
      flushPara();
      flushList();
      quote.push(line);
      continue;
    }
    // Any non-blockquote line ends an open blockquote run.
    flushQuote();
    if (line.trim().startsWith("```")) {
      flushPara();
      flushList();
      code = [];
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      flushPara();
      flushList();
      const level = heading[1].length;
      const Tag = `h${Math.min(level, 6)}` as keyof JSX.IntrinsicElements;
      // Review m11: headings get the inline pass too (bold, code and [n] marks render, never literally).
      const hRun = blockRun();
      blocks.push(<Tag key={kp("h")}>{renderInline(heading[2], cite, kp("h"), hRun)}</Tag>);
      placeAfterBlock(hRun, "ha");
      key += 1;
      continue;
    }
    // GFM pipe table: a candidate row immediately followed by a
    // `| --- | ---: |`-style separator row.
    if (isTableCandidateRow(line) && i + 1 < lines.length && isTableSeparatorRow(lines[i + 1])) {
      flushPara();
      flushList();
      const header = splitTableRow(line);
      const aligns = splitTableRow(lines[i + 1]).map(parseAlign);
      const bodyRows: string[][] = [];
      let j = i + 2;
      while (j < lines.length && isTableCandidateRow(lines[j])) {
        bodyRows.push(splitTableRow(lines[j]));
        j += 1;
      }
      i = j - 1; // for-loop's i++ then resumes right after the table block
      if (bodyRows.length === 0) {
        // Review M3: a header + separator with NO body rows (e.g. every row stripped by the post-check) renders
        // nothing — never an empty, broken-looking table.
        continue;
      }
      const base = kp("t");
      const tRun = blockRun();
      blocks.push(
        <div key={base} className={styles.tableWrap}>
          <table>
            <thead>
              <tr>
                {header.map((h, ci) => (
                  <th key={ci} style={aligns[ci] ? { textAlign: aligns[ci] } : undefined}>
                    {renderInline(h, cite, `${base}-th-${ci}`, tRun)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {bodyRows.map((row, ri) => (
                <tr key={ri}>
                  {header.map((_, ci) => (
                    <td key={ci} style={aligns[ci] ? { textAlign: aligns[ci] } : undefined}>
                      {row[ci] !== undefined
                        ? renderInline(row[ci], cite, `${base}-td-${ri}-${ci}`, tRun)
                        : null}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      placeAfterBlock(tRun, "ta");
      key += 1;
      continue;
    }
    const ulItem = /^\s*[-*]\s+(.*)$/.exec(line);
    const olItem = ulItem ? null : /^\s*\d+[.)]\s+(.*)$/.exec(line);
    if (ulItem || olItem) {
      const type = ulItem ? "ul" : "ol";
      flushPara();
      if (list.length > 0 && listType !== type) flushList();
      listType = type;
      list.push((ulItem ?? olItem)![1]);
      continue;
    }
    if (line.trim() === "") {
      flushPara();
      flushList();
      continue;
    }
    flushList();
    para.push(line.trim());
  }
  if (code !== null) {
    // Unterminated fence (mid-stream draft): render what we have.
    blocks.push(
      <pre key={kp("pre")} dir="ltr">
        <code>{code.join("\n")}</code>
      </pre>,
    );
    key += 1;
  }
  flushPara();
  flushList();
  flushQuote();

  return blocks;
}

export function Markdown({
  markdown,
  citations = [],
  onCiteClick = () => {},
  renderCite,
  citeLabel,
  afterCites,
  className,
}: MarkdownProps) {
  const citeIds = new Set(citations.map((c) => c.cite_id));
  const cite: CiteRenderer =
    renderCite ??
    ((n, key) =>
      citeIds.has(n) ? (
        <button key={key} type="button" className={styles.cite} onClick={() => onCiteClick(n)}>
          {citeLabel ? citeLabel(n) : `[${n}]`}
        </button>
      ) : null);
  // A fresh placement state per render: rendering stays pure (StrictMode's double render places the same items).
  const ctx: AfterCtx | null = afterCites ? { afterCites, placed: new Set<string>() } : null;
  const blocks = buildBlocks(markdown, cite, "b", ctx);
  return <div className={[styles.markdown, className].filter(Boolean).join(" ")}>{blocks}</div>;
}
