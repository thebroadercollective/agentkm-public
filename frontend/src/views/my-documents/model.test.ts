// PUS-T5.2 (session 142 lane E-UI): the size-total gate (a selection under, at and over the remaining quota) and the
// status-chip mapping for the six wire values of CONTRACTS C-C 3.2 (plus the figure re-index reading of a `queued`
// row whose detail says `figure_deferred`).
import { describe, expect, it } from "vitest";

import { DOC_STATUSES, type DocStatus } from "../../api/store";
import { MiB, storeView } from "../../api/storeFixtures";
import { chipFor, gateSelection, overByText } from "./model";

const sel = (...sizes: number[]) => sizes.map((size, i) => ({ relpath: `f${i}.pdf`, size }));

describe("the size total before upload", () => {
  const store = storeView({
    remaining_bytes: 10 * MiB,
    upload_limit_bytes: 8 * MiB,
    max_files_per_session: 3,
  });

  it("under the remaining quota: allowed, with the total", () => {
    const g = gateSelection(sel(3 * MiB, 4 * MiB), store);
    expect(g).toEqual({ ok: true, totalBytes: 7 * MiB, oversize: [] });
  });

  it("exactly at the remaining quota: allowed (the server refuses only selection > remaining)", () => {
    expect(gateSelection(sel(5 * MiB, 5 * MiB), store)).toEqual({
      ok: true,
      totalBytes: 10 * MiB,
      oversize: [],
    });
  });

  it("one byte over: blocked, over by the difference", () => {
    const g = gateSelection(sel(5 * MiB, 5 * MiB + 1), store);
    expect(g).toEqual({
      ok: false,
      reason: "over_quota",
      totalBytes: 10 * MiB + 1,
      overByBytes: 1,
    });
    expect(overByText(1)).toBe("over by 0.1 MB");
  });

  it("well over: the 'over by N MB' figure is the difference, rounded up", () => {
    const g = gateSelection(sel(8 * MiB, 7 * MiB), store);
    expect(g.ok).toBe(false);
    if (!g.ok && g.reason === "over_quota")
      expect(overByText(g.overByBytes)).toBe("over by 5.0 MB");
  });

  it("a file over the per-file cap is named as a warning, not a block: the server, which knows which types it takes, decides (review MINOR-1)", () => {
    const g = gateSelection(
      [
        { relpath: "notes.pdf", size: 1 * MiB },
        { relpath: "holiday.mp4", size: 8 * MiB + 1 },
      ],
      store,
    );
    expect(g).toEqual({ ok: true, totalBytes: 9 * MiB + 1, oversize: ["holiday.mp4"] });
  });

  it("more files than one session takes is refused before any byte moves", () => {
    expect(gateSelection(sel(1, 1, 1, 1), store)).toEqual({
      ok: false,
      reason: "too_many_files",
      max: 3,
    });
  });

  it("an empty selection is not an upload", () => {
    expect(gateSelection([], store)).toEqual({ ok: false, reason: "empty" });
  });

  it("a frozen or disabled store takes nothing", () => {
    expect(gateSelection(sel(1), storeView({ enabled: false, frozen: true }))).toEqual({
      ok: false,
      reason: "store_off",
    });
  });
});

describe("the status chips", () => {
  const expected: Record<DocStatus, [string, string]> = {
    failed: ["Failed", "error"],
    waiting_for_ocr: ["Waiting for OCR", "warn"],
    queued: ["Queued", "neutral"],
    figures_pending: ["Searchable · figures pending", "accent"],
    searchable: ["Searchable", "ok"],
    fully_processed: ["Fully processed", "ok"],
  };

  it.each(DOC_STATUSES.map((s) => [s]))("%s has its screen text", (s) => {
    const c = chipFor(s);
    expect([c.label, c.tone]).toEqual(expected[s]);
  });

  it("covers exactly the six wire values", () => {
    expect([...DOC_STATUSES].sort()).toEqual(Object.keys(expected).sort());
  });

  it("queued with figure_deferred reads 'Searchable · re-indexing figures' (C-C 3.2)", () => {
    expect(chipFor("queued", true).label).toBe("Searchable · re-indexing figures");
    expect(chipFor("searchable", true).label).toBe("Searchable");
  });

  it("an unknown wire value is shown as itself, never as a known state", () => {
    expect(chipFor("archived" as DocStatus)).toEqual({ label: "archived", tone: "neutral" });
  });
});
