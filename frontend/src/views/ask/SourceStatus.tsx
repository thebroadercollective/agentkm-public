// The selected conversation source's standing (session 141 lane UIWIRE; DESIGN §4.2, §5.3), shown at the top of the
// sources rail for the [n] the reader selected anywhere on the page:
//   - a source that no longer resolves says so (the answer still shows it as it was cited);
//   - a KNOWLEDGE PAGE cite names the revision the turn saw, says "page updated since" when the page's current
//     revision differs, and opens that revision's text ("Show as cited") — pages are regenerated, so the current
//     page may no longer say what the answer cited (P10).
// The rail entry itself is today's CitationRail (its "Open page" opens the CURRENT page; CitationRail is not this
// lane's file) — this card carries the "open the revision the turn saw" link (DESIGN §4.2).
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { getPage, getPageAtRevision } from "../../api/endpoints";
import { resolveCite } from "../../components/CitationRail";
import { Markdown } from "../../components/Markdown";
import { useScope } from "../../components/scope/ScopeContext";
import { goneCopy } from "../../components/sourceGone";
import { Badge, Button, Icon, Modal, Spinner, StatusLine } from "../../components/ui";
import { PAGE_LINK } from "../../components/sourceText";
import type { ConvSource } from "../askReducer";
import styles from "./SourceStatus.module.css";

const linkName = (_m: string, _id?: string, linked?: string, bare?: string) => linked ?? bare ?? "";
// A source marker together with the whitespace before it ("16 bar [[c:4]]." -> "16 bar."), and one at the start of a
// line together with the whitespace after it. Only the marker's own whitespace is consumed: text without a marker
// keeps every byte (review r1 F1 — "Show as cited" must not rewrite e.g. a table cell's "x : y").
const MARKER_AT_START = /^\[\[(?:c|claim|rel):[^\]\n]+\]\][ \t]*/;
const MARKER = /[ \t]*\[\[(?:c|claim|rel):[^\]\n]+\]\]/g;
const HAS_MARKER = /\[\[(?:c|claim|rel):[^\]\n]+\]\]/;
// A list item (optionally quoted, as in the conflict callout) left with no content once its markers are gone.
const EMPTY_ITEM = /^[ \t]*(?:>[ \t]*)*(?:[-*+]|\d+[.)])[ \t]*$/;

/** A stored page revision as reading text: the renderer's leading `# title` line dropped (the dialog has its own
 * title), `[[c:…]]` / `[[claim:…]]` / `[[rel:…]]` source markers removed with their own whitespace (they open the CURRENT page's
 * sources, never this revision's), list items that held only markers dropped, and `[[Entity]]` links shown as their
 * name. Fenced code, and every line without a marker or link, is left byte for byte. */
export function pageRevisionText(markdown: string): string {
  const lines = markdown.split("\n");
  if (lines.length > 0 && /^#\s+\S/.test(lines[0])) {
    lines.shift();
    while (lines.length > 0 && lines[0] === "") lines.shift();
  }
  let fence = false;
  const out: string[] = [];
  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      fence = !fence;
      out.push(line);
      continue;
    }
    if (fence || !HAS_MARKER.test(line)) {
      out.push(fence ? line : line.replace(PAGE_LINK, linkName));
      continue;
    }
    const stripped = line
      .replace(MARKER_AT_START, "")
      .replace(MARKER, "")
      .replace(PAGE_LINK, linkName);
    if (EMPTY_ITEM.test(stripped)) continue;
    out.push(stripped);
  }
  return out.join("\n");
}

type PageState =
  | { kind: "loading" }
  | { kind: "ready"; currentRev: number; markdown: string | null }
  | { kind: "error"; detail: string };

type RevText =
  { kind: "loading" } | { kind: "ready"; text: string } | { kind: "error"; detail: string };

function errText(e: unknown, fallback: string): string {
  return e instanceof Error && e.message ? e.message : fallback;
}

function PageRevision({
  source,
  pageId,
  title,
}: {
  source: ConvSource;
  pageId: string;
  title: string;
}) {
  const rev = typeof source.rev === "number" ? source.rev : null;
  const [page, setPage] = useState<PageState>({ kind: "loading" });
  const [open, setOpen] = useState(false);
  const [text, setText] = useState<RevText>({ kind: "loading" });

  useEffect(() => {
    setPage({ kind: "loading" });
    setOpen(false);
    let cancelled = false;
    getPage(pageId)
      .then(
        (p) =>
          !cancelled &&
          setPage({ kind: "ready", currentRev: p.current_rev, markdown: p.markdown ?? null }),
      )
      .catch(
        (e: unknown) =>
          !cancelled &&
          setPage({ kind: "error", detail: errText(e, "the page could not be read") }),
      );
    return () => {
      cancelled = true;
    };
  }, [pageId, rev]);

  const currentRev = page.kind === "ready" ? page.currentRev : null;
  // The cited revision IS the current one: GET /pages/{id} already returned its text (r1 F9), no diff read.
  const currentMarkdown = page.kind === "ready" && currentRev === rev ? page.markdown : null;
  useEffect(() => {
    if (!open || rev === null || currentRev === null) return;
    if (currentMarkdown !== null) {
      setText({ kind: "ready", text: pageRevisionText(currentMarkdown) });
      return;
    }
    setText({ kind: "loading" });
    let cancelled = false;
    getPageAtRevision(pageId, rev, currentRev)
      .then((t) => !cancelled && setText({ kind: "ready", text: pageRevisionText(t) }))
      .catch(
        (e: unknown) =>
          !cancelled &&
          setText({ kind: "error", detail: errText(e, "this revision could not be read") }),
      );
    return () => {
      cancelled = true;
    };
  }, [open, pageId, rev, currentRev, currentMarkdown]);

  const updated = rev !== null && currentRev !== null && currentRev !== rev;
  return (
    <>
      <p className={styles.line}>
        <Icon name="browse" size={14} />
        {rev === null ? (
          <span>The revision this answer saw was not recorded; the page opens as it is now.</span>
        ) : (
          <span>
            As cited: revision {rev}
            {updated && (
              <>
                {" "}
                <Badge tone="warn">page updated since</Badge> now revision {currentRev}
              </>
            )}
          </span>
        )}
      </p>
      {page.kind === "error" && (
        <StatusLine tone="error">The page could not be checked: {page.detail}</StatusLine>
      )}
      <div className={styles.actions}>
        {rev !== null && currentRev !== null && (
          <Button size="sm" variant="secondary" onClick={() => setOpen(true)}>
            Show as cited
          </Button>
        )}
        {updated && (
          // DESIGN §4.2: a page citation opens the page at the revision the turn saw — the existing revision view,
          // cited revision on the left, the current one beside it (review r1 F4, option a).
          <Link
            className={styles.link}
            to={`/pages/${encodeURIComponent(pageId)}/diff?from=${rev}&to=${currentRev}`}
          >
            Open revision {rev} beside the current page
            <Icon name="external" size={14} />
          </Link>
        )}
        <Link className={styles.link} to={`/pages/${encodeURIComponent(pageId)}`}>
          {updated ? "Open the current page" : "Open page"}
          <Icon name="external" size={14} />
        </Link>
      </div>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title={`${title} — revision ${rev ?? ""}`}
        size="lg"
      >
        {updated && (
          <p className={styles.note} role="note">
            <Icon name="info" size={14} />
            This is the text the answer cited. The page has been updated since (now revision{" "}
            {currentRev}).
          </p>
        )}
        {text.kind === "loading" && <Spinner label="Loading the revision" />}
        {text.kind === "error" && (
          <StatusLine tone="error">The revision could not be loaded: {text.detail}</StatusLine>
        )}
        {text.kind === "ready" && <Markdown markdown={text.text} />}
      </Modal>
    </>
  );
}

export function SourceStatus({ source }: { source: ConvSource | null | undefined }) {
  // PUS-P5-X2: in a personal store a source that no longer resolves was deleted, or replaced by a newer version.
  // W11-DEL DEL-7 (D-04): in the team corpus a cited PASSAGE was removed by an administrator, or its document processed
  // again; a knowledge PAGE that no longer resolves keeps today's words (a page is not a document's passage).
  const { scope } = useScope();
  if (!source) return null;
  const r = resolveCite(source.citation);
  const isPage = r.variant === "page";
  if (source.available && !isPage) return null;
  const copy = goneCopy("unknown", scope);
  const pageGone = !source.available && scope !== "mine" && isPage;
  return (
    <section className={styles.card} aria-label={`Source ${source.citeN} status`}>
      <h3 className={styles.head}>
        [{source.citeN}] {r.variant === "unrenderable" ? "Source" : r.title}
      </h3>
      {!source.available && !pageGone && (
        <p className={styles.gone} role="note" data-testid="source-gone">
          <Icon name="warning" size={14} />
          <strong>{copy.title}.</strong> {copy.text}
        </p>
      )}
      {pageGone && (
        <p className={styles.gone} role="note">
          <Icon name="warning" size={14} />
          This source is no longer available. The answers show it as it was cited.
        </p>
      )}
      {isPage && source.available && (
        <PageRevision source={source} pageId={r.pageId} title={r.title} />
      )}
    </section>
  );
}
