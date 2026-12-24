// A conversation-global [n] outside an answer's prose (session 141 lane UIWIRE; DESIGN §4.2 "hover/click a [n]
// anywhere opens the same source view"): in the user's own follow-up text and in the reading chip's "Following up
// on [3], [5]". Each mark is the same control as an answer mark — click selects the source in the rail, hover /
// focus tints its rail entry — and only numbers the conversation KNOWS become marks ("[2024]" stays text). The
// mark keeps its brackets here: the user typed "[3]", and the reading says "Following up on [3]".
import type { ReactNode } from "react";

import styles from "./CiteRefs.module.css";
import { citeParts } from "./conversationModel";

export interface CiteHandlers {
  known: ReadonlySet<number>;
  activeCiteId: number | null;
  hoverCiteId: number | null;
  onCiteClick: (n: number) => void;
  onCiteHover: (n: number | null) => void;
  citeLabel: (n: number) => string | undefined;
}

export function CiteMark({ n, h }: { n: number; h: CiteHandlers }) {
  const title = h.citeLabel(n);
  const cls = [
    styles.mark,
    h.activeCiteId === n ? styles.active : "",
    h.hoverCiteId === n ? styles.hover : "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <button
      type="button"
      className={cls}
      data-cite-ref={n}
      aria-label={title ? `Source ${n}: ${title}` : `Source ${n}`}
      aria-pressed={h.activeCiteId === n}
      onClick={() => h.onCiteClick(n)}
      onMouseEnter={() => h.onCiteHover(n)}
      onMouseLeave={() => h.onCiteHover(null)}
      onFocus={() => h.onCiteHover(n)}
      onBlur={() => h.onCiteHover(null)}
    >
      [{n}]
    </button>
  );
}

/** `text` with every known `[n]` as a mark; without handlers (or no known number) the text is returned as is. */
export function CiteText({ text, h }: { text: string; h: CiteHandlers | null }): ReactNode {
  if (!h) return text;
  const parts = citeParts(text, h.known);
  if (parts.every((p) => "text" in p)) return text;
  return parts.map((p, i) =>
    "cite" in p ? <CiteMark key={`c${i}`} n={p.cite} h={h} /> : <span key={`t${i}`}>{p.text}</span>,
  );
}
