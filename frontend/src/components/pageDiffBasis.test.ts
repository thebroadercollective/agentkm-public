// OI-94 — the basis→label map is the single source of truth for how a page_diff
// is described AND for whether it has anything to publish. These tests pin the
// three bases the backend actually mints (src/km/synth/revision.py: 'lint',
// 'overview_degraded', 'diff_gate') plus the unknown-basis fallback.
import { describe, expect, it } from "vitest";

import { PAGE_DIFF_BASES, describeBasis } from "./pageDiffBasis";

describe("describeBasis", () => {
  it("labels a citation-lint failure and marks it as filing no revision", () => {
    const info = describeBasis("lint");
    expect(info.basis).toBe("lint");
    expect(info.shortLabel).toBe("citation-lint failure");
    expect(info.label).toBe("Citation-lint failure");
    expect(info.filesRevision).toBe(false);
    expect(info.noRevisionReason).toContain("no revision was committed");
  });

  it("labels a diff-gate flag as the ONE basis that persists a publishable revision", () => {
    const info = describeBasis("diff_gate");
    expect(info.shortLabel).toBe("diff-gate flag");
    expect(info.label).toBe("Diff-gate flag");
    expect(info.filesRevision).toBe(true);
    expect(info.noRevisionReason).toBeUndefined();
  });

  it("labels overview_degraded distinctly — NOT as a diff-gate flag (the OI-94 defect)", () => {
    const info = describeBasis("overview_degraded");
    expect(info.shortLabel).not.toContain("diff-gate");
    expect(info.label).not.toContain("Diff-gate");
    expect(info.shortLabel).toBe("overview-degraded (regen overflow)");
    expect(info.filesRevision).toBe(false);
    // The reviewer must not read this as "already published / superseded".
    expect(info.noRevisionReason).toContain("overflowed");
    expect(info.noRevisionReason).toContain("Keep prior");
  });

  it("falls back safely for an unknown/absent basis without claiming diff-gate", () => {
    const unknown = describeBasis("some_future_basis");
    expect(unknown.basis).toBe("some_future_basis");
    expect(unknown.shortLabel).toBe('unrecognized basis "some_future_basis"');
    // Fail safe: an unknown basis is NOT assumed to have a publishable revision.
    expect(unknown.filesRevision).toBe(false);
    expect(unknown.noRevisionReason).toBeTruthy();

    const missing = describeBasis(undefined);
    expect(missing.shortLabel).toBe("unrecognized basis (none)");
    expect(missing.filesRevision).toBe(false);

    const nonString = describeBasis(42);
    expect(nonString.filesRevision).toBe(false);
    expect(nonString.shortLabel).toContain("42");
  });

  it("covers exactly the three bases the producer mints", () => {
    expect(Object.keys(PAGE_DIFF_BASES).sort()).toEqual(["diff_gate", "lint", "overview_degraded"]);
  });
});
