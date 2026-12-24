// Entity/topic page browse surface (Design §8; Wave-5 minimal UI). Presentational:
// the page payload + revision list come from GET /pages/{id} and /pages/{id}/revisions
// (fetched by the parent, mirroring the TensionTable pattern). Pages are PROJECTIONS
// (invariant 2) — there is no edit affordance here.
//
// Wave-6a (Task A3): renders `markdown` through the shared `Markdown` component
// instead of a raw `<pre>`, and resolves the two `[[...]]` marker families the
// mechanical renderers emit (src/km/synth/render.py):
//
//   [[c:<cluster_id>]] / [[claim:<claim_id>]] / [[rel:<relation_id>]] — citation markers.
//     Session 138 (OI-776; relations OI-1391): each renders as a `[source]`/`[claim]` BUTTON
//     that calls `onSourceClick("c:<id>" | "claim:<id>" | "rel:<id>")`; the route parent opens the Sources drawer (GET /pages/{id}/sources).
//   [[<entity_id>|Other Entity]]                — a link to another thing (relations bullets).
//     The name renders as plain text with a small clickable `[n]` suffix that invokes
//     `onWikiLink(name, id)`; the parent opens the thing. On a page written before the links
//     carried ids (OI-1390), and in the model's own words, it is `[[Other Entity]]`: no id.
//
// Implementation note: `Markdown` (owned by A1a, not touched here) only turns a
// literal `[<digits>]` into a clickable button when that number is in its
// `citations` prop — there's no generic link syntax. So wiki-links are turned into
// synthetic small-integer "citations" (scoped to this render only, resolved back to
// the entity name via `links`) purely to reuse that existing click affordance.
import { useMemo } from "react";

import { Markdown } from "../components/Markdown";
import type { Citation } from "../api/types";
import { useScope } from "../components/scope/ScopeContext";
import { revisionSourceLabel } from "../components/sourceGone";
import { PAGE_LINK } from "../components/sourceText";
import { Badge } from "../components/ui/Badge";
import styles from "./PageView.module.css";

export interface PageMeta {
  page_id: string;
  kind: string;
  entity_id: string | null;
  topic_slug: string | null;
  title: string;
  current_rev: number;
  markdown: string | null;
  generator_version: string | null;
}

export interface PageRevisionMeta {
  rev: number;
  claim_set_hash: string;
  generator_version: string;
  diff_flagged: boolean;
  is_current: boolean;
  created_at: string | null;
  /** W11-DEL D-04 (R-147-72 / R-147-73; DEL-6's D-7): the facts and relations this KEPT revision cites that are no
   * longer in the store (removed, or processed again: the two cannot be told apart once a fact's row is gone); absent
   * on an older server. */
  sources_gone?: number;
}

export interface PageViewProps {
  page: PageMeta;
  revisions: PageRevisionMeta[];
  /** open the from→to diff (e.g. current vs a selected revision). */
  onDiff?: (fromRev: number, toRev: number) => void;
  /** a link's [n] marker was clicked; `entityId` is absent on a link that carries only the name. */
  onWikiLink?: (name: string, entityId?: string) => void;
  /** a [source]/[claim] marker was clicked; `marker` is `c:<cluster_id>`, `claim:<claim_id>` or `rel:<relation_id>`. */
  onSourceClick?: (marker: string) => void;
}

/** What a synthetic [n] id in this render stands for. */
type Marker =
  | { type: "wiki"; name: string; entityId?: string }
  | { type: "source"; marker: string; label: string };

interface PreparedMarkdown {
  text: string;
  citations: Citation[];
  links: Map<number, Marker>;
}

/** A synthetic Citation only needs `cite_id` — Markdown.tsx uses the rest of the
 * shape nowhere, it only builds a Set of cite_ids to decide what's clickable. */
function blankCitation(citeId: number): Citation {
  return {
    cite_id: citeId,
    chunk_id: "",
    doc_id: "",
    doc_title: "",
    page: null,
    char_start: 0,
    char_end: 0,
    visual: false,
  };
}

/** Both mechanical page renderers (`km/synth/entity_page.py:138`,
 * `topic_page.py:132`) unconditionally emit `# {entity_name}` as the markdown's
 * literal first line, byte-identical to this component's own `page.title` — a
 * structural convention (not a per-page accident), so stripping is safe generally,
 * not just for one fixture. Left in place, it renders as a second, redundant <h1>
 * under the header's own <h1>{page.title}</h1>. Only the very first line is a
 * candidate — a `#` heading appearing later in the body is real page content. */
function stripLeadingTitleHeading(markdown: string): string {
  const newlineIndex = markdown.indexOf("\n");
  const firstLine = newlineIndex === -1 ? markdown : markdown.slice(0, newlineIndex);
  if (!/^#\s+\S/.test(firstLine)) return markdown;
  return newlineIndex === -1 ? "" : markdown.slice(newlineIndex + 1).replace(/^\n+/, "");
}

function prepareMarkdown(markdown: string): PreparedMarkdown {
  const links = new Map<number, Marker>();
  let nextId = 1;
  // Source markers use their own id range (1000+) so wiki-link [n] numbering is unaffected.
  let nextSourceId = 1000;
  const replaceWikilinks = (s: string) =>
    s.replace(PAGE_LINK, (_match, entityId?: string, linked?: string, bare?: string) => {
      const inner = linked ?? bare ?? "";
      if (!entityId && /^(c|claim|rel):/.test(inner)) {
        const sid = nextSourceId;
        nextSourceId += 1;
        links.set(sid, {
          type: "source",
          marker: inner,
          label: inner.startsWith("claim:") ? "[claim]" : "[source]",
        });
        return `[${sid}]`;
      }
      const id = nextId;
      nextId += 1;
      links.set(id, { type: "wiki", name: inner, entityId });
      return `${inner} [${id}]`;
    });

  // Linkify OUTSIDE fenced code only — a `[[Foo]]` inside a ``` fence is literal
  // code sample, not a wiki-link, and must not become a clickable marker
  // (gate m3). Fence detection mirrors Markdown.tsx (a ```-prefixed trimmed line
  // toggles the region).
  let inFence = false;
  const text = stripLeadingTitleHeading(markdown)
    .split("\n")
    .map((line) => {
      if (line.trim().startsWith("```")) {
        inFence = !inFence;
        return line;
      }
      return inFence ? line : replaceWikilinks(line);
    })
    .join("\n");

  const citations = Array.from(links.keys()).map(blankCitation);
  return { text, citations, links };
}

export function PageView({ page, revisions, onDiff, onWikiLink, onSourceClick }: PageViewProps) {
  const prepared = useMemo(
    () => (page.markdown ? prepareMarkdown(page.markdown) : null),
    [page.markdown],
  );
  // Defensive: a malformed 200 (e.g. an unexpected object shape) must not white-screen
  // the page — fall back to the existing "No revisions." empty state below instead of
  // throwing on .find/.map.
  const safeRevisions = Array.isArray(revisions) ? revisions : [];
  const { scope } = useScope();

  return (
    <div className={styles.page}>
      {prepared ? (
        <Markdown
          className={styles.body}
          markdown={prepared.text}
          citations={prepared.citations}
          citeLabel={(citeId) => {
            const m = prepared.links.get(citeId);
            return m?.type === "source" ? m.label : `[${citeId}]`;
          }}
          onCiteClick={(citeId) => {
            const m = prepared.links.get(citeId);
            if (!m) return;
            if (m.type === "wiki") onWikiLink?.(m.name, m.entityId);
            else onSourceClick?.(m.marker);
          }}
        />
      ) : (
        <p className={styles.empty}>No published revision yet.</p>
      )}

      <h2 className={styles.revHeading}>Revisions</h2>
      <div className={styles.tableWrap}>
        <table className={styles.revs} aria-label="Revisions">
          <thead>
            <tr>
              <th className={styles.num}>Rev</th>
              <th>Generator</th>
              <th>State</th>
              <th>Claim-set hash</th>
              <th>Created</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {safeRevisions.map((r) => {
              // the team corpus only: scope `mine` keeps its page history as it was (REVIEW-DEL7 m-1)
              const gone = scope === "mine" ? null : revisionSourceLabel(r.sources_gone);
              return (
                <tr key={r.rev} className={r.is_current ? styles.current : undefined}>
                  <td className={styles.num}>{r.rev}</td>
                  <td>{r.generator_version}</td>
                  <td>
                    {r.is_current && <Badge tone="ok">current</Badge>}
                    {r.diff_flagged && <Badge tone="warn">diff-flagged</Badge>}
                    {gone && (
                      <span
                        title={
                          "A source this revision cites has left the knowledge base. The revision is kept as " +
                          "it was written."
                        }
                      >
                        <Badge tone="neutral">{gone}</Badge>
                      </span>
                    )}
                  </td>
                  <td>
                    <code className={styles.hash}>{r.claim_set_hash.slice(0, 12)}</code>
                  </td>
                  <td>{r.created_at ?? ""}</td>
                  <td className={styles.actionCell}>
                    {onDiff && page.current_rev > 0 && r.rev !== page.current_rev && (
                      <button
                        type="button"
                        className={styles.difflink}
                        onClick={() => onDiff(r.rev, page.current_rev)}
                      >
                        diff vs current
                      </button>
                    )}
                  </td>
                </tr>
              );
            })}
            {safeRevisions.length === 0 && (
              <tr>
                <td colSpan={6} className={styles.empty}>
                  No revisions.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
