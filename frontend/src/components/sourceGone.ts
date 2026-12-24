// A past answer keeps its citations when a cited passage leaves the store; such a citation must read as gone, never a
// dead link or "could not be loaded: chunk … not found".
//
// SCOPE `mine` (PUS-P5-X2, session 142 lane E-UI; km.pus.delete keeps answers, traces and conversations on purpose):
// a gone chunk's view is the same 404 as a missing one (CONTRACTS C-C 3.1: "a foreign id and a missing id return the
// same 404 body"), and a conversation source reads `available: false`. A cited passage is gone for one of THREE
// reasons the UI cannot tell apart from that signal: the owner deleted the document; a re-sync replaced it with a
// newer version (a new doc_id); or a re-index (the figure-deferred re-index, DESIGN 141b "Past answers that cited the
// old chunks show 'source updated'") replaced its chunks while the document stays in the store under the same doc_id.
// So the text names both outcomes and never asserts a deletion (session 142 E-UI review MAJOR-1). Unchanged here.
//
// THE SHARED STORE (W11-DEL DEL-7; PLAN-W11DEL r0 D-04, rulings R-147-72 / R-147-73; DESIGN-W11DEL r1 A45.7): past
// answers, conversation sources and old page revisions are KEPT when an admin removes a document, and a cited passage
// that left the store reads "source removed or updated", not a load error. A chunk view's 404 in the team corpus means
// just that: the id came from a stored answer or page, so it existed. When the request names the citation's document
// (`?doc_id=`, DEL-6's D-6: the team corpus only) the 404 also says `source_state` at its top level: "removed" (no
// such document row: removed by an admin, or replaced by a newer version) or "updated" (the document stays and was
// processed again, so the passage was replaced). Without it the words name both, as in scope `mine`.
import { ApiError } from "../api/client";
import type { RequestScope } from "../api/scope";

export const SOURCE_GONE_TITLE = "Source deleted or updated";
export const SOURCE_GONE_TEXT =
  "This passage is no longer in your store: its document was deleted, or replaced by a newer version. " +
  "The answer shows it as it was cited.";

/** What became of a source that left the store; `unknown` when the server does not say which of the two. */
export type GoneState = "removed" | "updated" | "unknown";

/** The REMOVED / UPDATED state a chunk view's 404 names (`source_state`, at its top level; DEL-6's D-6). */
export function namedSourceState(body: unknown): "removed" | "updated" | null {
  if (body === null || typeof body !== "object") return null;
  const v = (body as { source_state?: unknown }).source_state;
  return v === "removed" || v === "updated" ? v : null;
}

/** Whether a failed source read means the source left the store, and how; null for an ordinary failure.
 * Scope `mine`: a 404 (no state is ever named there: one body for a foreign and a missing id). The team corpus: a 404,
 * with the state the server names. */
export function goneState(e: unknown, scope: RequestScope): GoneState | null {
  if (!(e instanceof ApiError)) return null;
  if (e.status !== 404) return null;
  if (scope === "mine") return "unknown";
  return namedSourceState(e.body) ?? "unknown";
}

/** The document id a chunk view sends with a citation (`?doc_id=`): the team corpus only, and only when the citation
 * names one (a synthesis answer's chunk citation does not). Scope `mine`: none, ever (CONTRACTS C-C 3.1). */
export function goneProbeDocId(
  docId: string | null | undefined,
  scope: RequestScope,
): string | undefined {
  if (scope === "mine") return undefined;
  return typeof docId === "string" && docId.length > 0 ? docId : undefined;
}

/** True when a failed source read means "no longer in the store" (see `goneState`). */
export function isGoneSource(e: unknown, scope: RequestScope): boolean {
  return goneState(e, scope) !== null;
}

export interface GoneCopy {
  title: string;
  text: string;
}

const SHARED_GONE: Record<GoneState, GoneCopy> = {
  unknown: {
    title: "Source removed or updated",
    text:
      "This passage is no longer in the knowledge base: its document was removed, or processed again and the " +
      "passage replaced. Where it is cited, it is shown as it was cited.",
  },
  removed: {
    title: "Source removed",
    text:
      "An administrator removed this passage's document from the knowledge base. Where it is cited, it is shown " +
      "as it was cited.",
  },
  updated: {
    title: "Source updated",
    text:
      "This passage's document was processed again and the passage was replaced. Where it is cited, it is shown " +
      "as it was cited.",
  },
};

/** The words for a gone source: scope `mine` keeps its own words whatever the state; the team corpus names it. */
export function goneCopy(state: GoneState, scope: RequestScope): GoneCopy {
  if (scope === "mine") return { title: SOURCE_GONE_TITLE, text: SOURCE_GONE_TEXT };
  return SHARED_GONE[state];
}

/** The page history's words for a kept revision that cites a fact or relation no longer in the store (DEL-6's D-7:
 * `sources_gone`, a count; removed and updated cannot be told apart once a fact's row is gone, so the words name
 * both). Null: none is gone, or the server did not say. */
export function revisionSourceLabel(sourcesGone: unknown): string | null {
  return typeof sourcesGone === "number" && sourcesGone > 0 ? "source removed or updated" : null;
}

/** The words of a page or answer marker whose fact or cluster is no longer in the store (DEL-6's D-8: `gone`; the
 * team corpus only). */
export const MARKER_GONE: GoneCopy = {
  title: "Source removed or updated",
  text:
    "The fact behind this marker is no longer in the knowledge base: its document was removed, or processed " +
    "again. The text shows it as it was written.",
};
