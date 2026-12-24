// OI-94 — page_diff `ref.basis` vocabulary, labels, and the "is there anything to
// publish?" predicate, in ONE place.
//
// The defect this closes: ReviewQueue.summarize and ReviewPreview.PageDiffBody both
// rendered `basis === 'lint' ? … : 'diff-gate flag'`, and Review.tsx routed only
// `basis === 'lint'` down the no-revision branch. An `overview_degraded` item — which,
// like lint, files NO revision (synth/revision.py:350-355) — was therefore MISLABELLED
// as a diff-gate flag and sent down the revision-fetch path, whose "the flagged revision
// is no longer available — it may already have been published or superseded" framing
// invites a reviewer to close it as resolved. It is not resolved: the page's overview
// overflowed the model window and the page is still degraded.
//
// Authoritative basis vocabulary (READ-ONLY source: src/km/synth/revision.py, which is
// the only caller of _file_page_diff): 'lint', 'diff_gate', 'overview_degraded'.
// `ref.basis` also appears on `supersession` items with a DIFFERENT vocabulary
// ('doc_version', …) — this module is for page_diff refs only.

export type PageDiffBasis = "lint" | "diff_gate" | "overview_degraded";

export interface PageDiffBasisInfo {
  /** The raw `ref.basis` value, echoed back (may be an unrecognized string). */
  basis: string;
  /** Sentence-case, for a standalone line: "Citation-lint failure on topic …". */
  label: string;
  /** Lower-case, for inline use: `page_diff (citation-lint failure) — …`. */
  shortLabel: string;
  /**
   * Does this basis persist a `diff_flagged` page_revision that /publish can bump to?
   * ONLY `diff_gate` does. Everything else — including any future/unknown basis — is
   * treated as no-revision, which fails safe: the UI offers keep-prior and never
   * fetches a revision that was never written.
   */
  filesRevision: boolean;
  /** Reviewer-facing explanation of why there is nothing to publish. */
  noRevisionReason?: string;
}

export const PAGE_DIFF_BASES: Record<PageDiffBasis, Omit<PageDiffBasisInfo, "basis">> = {
  lint: {
    label: "Citation-lint failure",
    shortLabel: "citation-lint failure",
    filesRevision: false,
    noRevisionReason:
      "Citation-lint failure: no revision was committed for this draft (an uncited page " +
      "is never published, NFR-5). Publishing would return 422 — use keep-prior, fix the " +
      "citations, and let regen re-run.",
  },
  diff_gate: {
    label: "Diff-gate flag",
    shortLabel: "diff-gate flag",
    filesRevision: true,
  },
  overview_degraded: {
    label: "Overview degraded (regen overflow)",
    shortLabel: "overview-degraded (regen overflow)",
    filesRevision: false,
    noRevisionReason:
      "Overview degraded (OI-92): the page's overview call overflowed the model window, so " +
      "regen deliberately committed NO revision — publishing an empty overview would pin it " +
      "at this claim-set hash and the page could never heal. Nothing here is published or " +
      "superseded, and the page is still degraded. Keep prior; the page re-renders by itself " +
      "on the next regen once the window/budget mismatch is fixed.",
  },
};

/**
 * Describe a page_diff `ref.basis`. Accepts `unknown` because `ref` is untyped
 * jsonb off the API; an unrecognized or non-string basis gets a fallback that is
 * explicit about being unrecognized and is treated as no-revision.
 */
export function describeBasis(basis: unknown): PageDiffBasisInfo {
  if (typeof basis === "string" && basis in PAGE_DIFF_BASES) {
    const known = PAGE_DIFF_BASES[basis as PageDiffBasis];
    return { basis, ...known };
  }
  const shown =
    basis === undefined || basis === null
      ? "(none)"
      : typeof basis === "string"
        ? `"${basis}"`
        : String(basis);
  return {
    basis: typeof basis === "string" ? basis : String(basis),
    label: `Unrecognized page_diff basis ${shown}`,
    shortLabel: `unrecognized basis ${shown}`,
    filesRevision: false,
    noRevisionReason:
      `This page_diff carries a basis this UI does not know (${shown}). Only a diff-gate ` +
      "flag persists a publishable revision, so no revision is fetched. Keep prior, and " +
      "report the unknown basis — the frontend basis map is out of date with the producer.",
  };
}
