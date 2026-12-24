// W11-DEL DEL-7: the one module that reads the removal routes (DEL-6's documents routes; L6's review accept). Every
// refusal reaches the screen as plain words, never as a class token. The fixtures are DEL-6's shapes (src/km/api/
// admin.py; DEL7-api-contract.txt): a whole-request refusal is a 409 / 422 whose detail is the token; a direction not
// done is a 409 / 503 whose body names the outcome. Synthetic ids and counts only.
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "./client";

vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>();
  return { ...actual, api: vi.fn() };
});
import { api } from "./client";

import {
  REMOVAL_REFUSALS,
  confirmOf,
  directVersion,
  directionOutcomeText,
  fileStepText,
  listDocuments,
  listWaitingVersions,
  outcomeText,
  previewRemoval,
  refusalIn,
  refusalOfError,
  refusalText,
  removalOffReason,
  removeDocuments,
  storedVersionOutcomeOfError,
  storedVersionOutcomeText,
} from "./removal";
import type { RemovalFileStep, VersionDirectionResult } from "./types";

const apiMock = vi.mocked(api);

afterEach(() => {
  vi.clearAllMocks();
});

describe("refusals", () => {
  it("finds a refusal token in a detail sentence or a body's detail (DEL-6's D-4)", () => {
    expect(refusalIn("the removal of the stored version was refused: removal_disabled")).toBe(
      "removal_disabled",
    );
    expect(refusalIn({ detail: "stale_confirmation" })).toBe("stale_confirmation");
    expect(refusalIn({ detail: "over_batch_cap: at most 10 documents a request" })).toBe(
      "over_batch_cap",
    );
    expect(refusalIn({ detail: "pending_rules: km.x" })).toBe("pending_rules");
    // the mocks' assumed 200 `refused` key is not a DEL-6 shape: not read
    expect(refusalIn({ refused: "stale_confirmation" })).toBeNull();
    // a direction's outcome token is not a removal refusal
    expect(refusalIn({ detail: "removal_refused" })).toBeNull();
    expect(refusalIn("not_removal_disabled_x")).toBeNull();
    expect(refusalIn("a version was refused")).toBeNull();
    expect(refusalIn(null)).toBeNull();
  });

  it("reads an ApiError's body first, then its message", () => {
    expect(refusalOfError(new ApiError(409, "x", { detail: "refused: removal_disabled" }))).toBe(
      "removal_disabled",
    );
    expect(refusalOfError(new ApiError(409, "refused: flip_order"))).toBe("flip_order");
    expect(refusalOfError(new Error("removal_disabled"))).toBeNull();
  });

  it("every refusal has plain words that name no class token and say nothing was removed", () => {
    for (const r of REMOVAL_REFUSALS) {
      const t = refusalText(r);
      expect(t).not.toMatch(/_/);
      expect(t).toMatch(/Nothing was removed/);
    }
    expect(refusalText("removal_disabled")).toMatch(/switched off/);
    expect(refusalText("removal_disabled")).not.toMatch(/\[removal\]/);
    expect(refusalText("over_batch_cap", { maxBatch: 25 })).toMatch(/at most 25/);
    expect(refusalText("stale_confirmation")).toMatch(/confirm again/);
  });

  it("every per-document and direction outcome has plain words", () => {
    for (const o of [
      "removed",
      "not_found",
      "removed_with_parent",
      "busy",
      "lock_timeout",
      "failed",
    ] as const) {
      expect(outcomeText(o)).not.toMatch(/_/);
    }
    expect(outcomeText("not_found")).toMatch(/Already gone/);
    expect(outcomeText("busy")).toMatch(/one of its jobs is running/);
    for (const o of [
      "done",
      "not_waiting",
      "stale",
      "not_possible",
      "removal_refused",
      "lock_timeout",
    ] as const) {
      expect(directionOutcomeText(o)).not.toMatch(/_/);
    }
  });
});

describe("the route wrappers", () => {
  it("lists documents with paging and a search term", async () => {
    apiMock.mockResolvedValue({ documents: [], total: 0, limit: 50, offset: 100, removal: {} });
    await listDocuments({ limit: 50, offset: 100, q: "pump manual" });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents?limit=50&offset=100&q=pump+manual");
  });

  it("lists waiting versions from the list read with held=true, each row's `waiting` (DEL-6's D-1)", async () => {
    const w = { old: "o1", held: true, item_id: "i1", overtaken: false, arrived: "2026-12-10" };
    apiMock.mockResolvedValueOnce({
      documents: [
        { doc_id: "n1", title: "Synthetic v2", filename: "v2.md", waiting: w },
        { doc_id: "n2", title: null, filename: "x.md", waiting: null },
      ],
      total: 1,
      offset: 0,
      limit: 500,
      removal: { enabled: true, max_batch: 10, pending_rules: [] },
    });
    expect(await listWaitingVersions()).toEqual({
      versions: [{ doc_id: "n1", title: "Synthetic v2", filename: "v2.md", ...w }],
      total: 1,
    });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents?limit=500&offset=0&held=true");
    expect(apiMock).not.toHaveBeenCalledWith("/admin/documents/versions");
  });

  it("previews several ids in one POST; the two values are confirm_documents / confirm_passages (D-3)", async () => {
    const preview = { documents: [], confirm_documents: 2, confirm_passages: 7, removal: {} };
    apiMock.mockResolvedValue(preview);
    expect(confirmOf(await previewRemoval(["d1", "d2"]))).toEqual({ documents: 2, passages: 7 });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents/preview", {
      method: "POST",
      body: JSON.stringify({ doc_ids: ["d1", "d2"] }),
    });
  });

  it("removes with the counts the admin saw; a per-document result comes back as a result", async () => {
    const result = {
      documents: [{ doc_id: "d1", outcome: "removed" }],
      by_outcome: { removed: 1 },
      earlier_file_steps: [],
    };
    apiMock.mockResolvedValue(result);
    const out = await removeDocuments(["d1"], { documents: 1, passages: 9 });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents/remove", {
      method: "POST",
      body: JSON.stringify({ doc_ids: ["d1"], confirm_documents: 1, confirm_passages: 9 }),
    });
    expect(out).toEqual({ kind: "result", result });
  });

  it("a whole-request refusal is a 409 / 422 whose detail is the token (D-4): words, detail and the new counts", async () => {
    const body = (detail: string, extra = {}) => ({
      detail,
      refused_detail: [],
      earlier_file_steps: [],
      ...extra,
    });
    apiMock.mockRejectedValueOnce(new ApiError(409, "removal_disabled", body("removal_disabled")));
    expect(await removeDocuments(["d1"], { documents: 1, passages: 1 })).toEqual({
      kind: "refused",
      refusal: "removal_disabled",
      text: refusalText("removal_disabled"),
      detail: [],
    });
    apiMock.mockRejectedValueOnce(
      new ApiError(409, "pending_rules", body("pending_rules", { refused_detail: ["km.pages"] })),
    );
    const pending = await removeDocuments(["d1"], { documents: 1, passages: 1 });
    expect(pending).toMatchObject({ kind: "refused", detail: ["km.pages"] });
    if (pending.kind === "refused") expect(pending.text).toMatch(/\(km\.pages\)/);
    apiMock.mockRejectedValueOnce(
      new ApiError(
        409,
        "stale_confirmation",
        body("stale_confirmation", { confirm_documents: 1, confirm_passages: 3 }),
      ),
    );
    expect(await removeDocuments(["d1"], { documents: 1, passages: 1 })).toMatchObject({
      kind: "refused",
      refusal: "stale_confirmation",
      now: { documents: 1, passages: 3 },
    });
    apiMock.mockRejectedValueOnce(
      new ApiError(422, "over_batch_cap: at most 2", { detail: "over_batch_cap: at most 2" }),
    );
    const cap = await removeDocuments(
      ["d1", "d2", "d3"],
      { documents: 3, passages: 3 },
      {
        maxBatch: 2,
      },
    );
    expect(cap).toMatchObject({ kind: "refused", refusal: "over_batch_cap" });
    if (cap.kind === "refused") expect(cap.text).toMatch(/at most 2/);
  });

  it("any other failure is thrown, not dressed as a refusal", async () => {
    apiMock.mockRejectedValueOnce(new ApiError(500, "boom"));
    await expect(removeDocuments(["d1"], { documents: 1, passages: 1 })).rejects.toThrow("boom");
  });

  it("directs a version with the stored version the admin saw and the counts of what goes", async () => {
    apiMock.mockResolvedValue({
      doc_id: "n1",
      direction: "replace",
      outcome: "done",
      removal: null,
    });
    await directVersion("n1", {
      direction: "replace",
      seen_old: "o1",
      confirm: { documents: 1, passages: 4 },
    });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents/n1/direct", {
      method: "POST",
      body: JSON.stringify({
        direction: "replace",
        seen_old: "o1",
        confirm_documents: 1,
        confirm_passages: 4,
      }),
    });
    apiMock.mockClear();
    await directVersion("n1", { direction: "keep_beside", seen_old: "o1" });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents/n1/direct", {
      method: "POST",
      body: JSON.stringify({ direction: "keep_beside", seen_old: "o1" }),
    });
  });

  it("a removing request is never sent without two readable counts (REVIEW-DEL7 m-4)", async () => {
    const bad = [
      undefined,
      { documents: Number.NaN, passages: 1 },
      { documents: 1, passages: undefined as unknown as number },
      { documents: -1, passages: 1 },
      { documents: 1.5, passages: 1 },
    ];
    for (const confirm of bad) {
      await expect(
        removeDocuments(["d1"], confirm as unknown as { documents: number; passages: number }),
      ).rejects.toThrow(/nothing was sent/);
      for (const direction of ["replace", "discard"] as const) {
        const out = await directVersion("n1", { direction, seen_old: "o1", confirm });
        expect(out).toMatchObject({
          kind: "refused",
          text: expect.stringMatching(/nothing was sent/),
        });
      }
    }
    expect(apiMock).not.toHaveBeenCalled();
    // removing nothing needs no counts: keep beside, and replace with the stored version gone
    apiMock.mockResolvedValue({ doc_id: "n1", direction: "keep_beside", outcome: "done" });
    await directVersion("n1", { direction: "keep_beside", seen_old: "o1" });
    await directVersion("n1", { direction: "replace", seen_old: null });
    expect(apiMock).toHaveBeenCalledTimes(2);
  });

  it("a direction that was not done is a 409 / 503 whose body names the outcome (D-5): plain words", async () => {
    const confirm = { documents: 1, passages: 1 };
    const notDone = (
      status: number,
      outcome: string,
      extra: Partial<VersionDirectionResult> = {},
    ) =>
      new ApiError(status, outcome, {
        detail: outcome,
        outcome,
        doc_id: "n1",
        direction: "replace",
        old: "o1",
        audit_id: null,
        removal: null,
        ...extra,
      });
    apiMock.mockRejectedValueOnce(notDone(409, "stale", { waiting: null }));
    expect(await directVersion("n1", { direction: "replace", seen_old: "o1", confirm })).toEqual({
      kind: "refused",
      outcome: "stale",
      text: directionOutcomeText("stale"),
      refusal: null,
    });
    apiMock.mockRejectedValueOnce(
      notDone(409, "removal_refused", {
        removal: {
          refused: "stale_confirmation",
          refused_detail: [],
          documents: [],
          by_outcome: {},
          earlier_file_steps: [],
        },
      }),
    );
    const b = await directVersion("n1", { direction: "discard", seen_old: "o1", confirm });
    expect(b).toMatchObject({
      kind: "refused",
      outcome: "removal_refused",
      refusal: "stale_confirmation",
      text: expect.stringMatching(/counts you confirmed no longer hold/),
    });
    apiMock.mockRejectedValueOnce(notDone(503, "lock_timeout"));
    expect(
      await directVersion("n1", { direction: "replace", seen_old: "o1", confirm }),
    ).toMatchObject({ outcome: "lock_timeout", text: expect.stringMatching(/locked in time/) });
    // removal_disabled: the detail alone (every direction while the lever is off)
    apiMock.mockRejectedValueOnce(
      new ApiError(409, "removal_disabled", { detail: "removal_disabled" }),
    );
    expect(await directVersion("n1", { direction: "keep_beside", seen_old: "o1" })).toMatchObject({
      kind: "refused",
      outcome: null,
      refusal: "removal_disabled",
      text: expect.stringMatching(/switched off/),
    });
    // a 422 that names no outcome: its sentence
    apiMock.mockRejectedValueOnce(new ApiError(422, "this direction removes a document"));
    expect(
      await directVersion("n1", { direction: "replace", seen_old: "o1", confirm }),
    ).toMatchObject({ kind: "refused", text: "this direction removes a document" });
    // a 500 is thrown, never dressed as a direction's outcome
    apiMock.mockRejectedValueOnce(new ApiError(500, "boom"));
    await expect(
      directVersion("n1", { direction: "replace", seen_old: "o1", confirm }),
    ).rejects.toThrow("boom");
  });

  it("a 200 whose outcome is not done is never shown as done", async () => {
    apiMock.mockResolvedValueOnce({ doc_id: "n1", direction: "replace", outcome: "stale" });
    expect(await directVersion("n1", { direction: "replace", seen_old: null })).toMatchObject({
      kind: "refused",
      outcome: "stale",
    });
  });
});

describe("the words of the removal's state, file steps and a refused accept", () => {
  it("removal off, unknown, or a rule not installed: not offered, with the reason; on: offered", () => {
    expect(removalOffReason(undefined)).toMatch(/does not say/);
    expect(removalOffReason({ enabled: false, max_batch: 5, pending_rules: [] })).toMatch(
      /switched off/,
    );
    expect(
      removalOffReason({ enabled: true, max_batch: 5, pending_rules: ["km.pages", "km.entities"] }),
    ).toMatch(/no removal rule installed \(km\.pages, km\.entities\)/);
    expect(removalOffReason({ enabled: true, max_batch: 5, pending_rules: [] })).toBeNull();
  });

  it("a file step is worded by its state (REVIEW-DEL7 m-8)", () => {
    const step = (state: RemovalFileStep["state"], error: string | null): RemovalFileStep => ({
      state,
      removed: {},
      error,
      problem_count: 0,
      resubmitted: false,
      raw_missing: false,
      audit_id: null,
    });
    expect(fileStepText(null)).toBeNull();
    expect(fileStepText(step("done", null))).toBeNull();
    expect(fileStepText(step("resubmitted", null))).toBeNull();
    expect(fileStepText(step("pending", "OSError"))).toMatch(/finishes that later/);
    expect(fileStepText(step("refused", "OtherRoots"))).toMatch(/ask the operator/);
    expect(fileStepText(step("refused", "OtherRoots"))).not.toMatch(/finishes that later/);
    expect(fileStepText(step("abandoned", "abandoned"))).toMatch(/abandoned by an operator/);
  });

  it("L6's accept refused with an Outcome token reads in plain words (REVIEW-DEL7 m-5)", () => {
    const e = (why: string) =>
      new ApiError(409, `the removal of the stored version was refused: ${why}`);
    expect(storedVersionOutcomeOfError(e("busy"))).toBe("busy");
    expect(storedVersionOutcomeOfError(e("lock_timeout"))).toBe("lock_timeout");
    expect(storedVersionOutcomeOfError(e("failed"))).toBe("failed");
    expect(storedVersionOutcomeOfError(e("removal_disabled"))).toBeNull();
    expect(storedVersionOutcomeOfError(new Error("refused: busy"))).toBeNull();
    for (const o of ["busy", "lock_timeout", "failed", "not_found"] as const) {
      expect(storedVersionOutcomeText(o)).toMatch(/^Nothing changed/);
      expect(storedVersionOutcomeText(o)).not.toMatch(/_/);
    }
    expect(storedVersionOutcomeText("busy")).toMatch(/job of the stored version is running/);
  });
});

// OI-1260 (the contract addition): the preview's confirm_digest goes back beside the two counts, only when the server
// gave one (an older server's preview has none: the body is the counts alone, as before); a document whose unit changed
// under its locks comes back changed_since_confirmed, in plain words, here and in a refused review accept.
describe("OI-1260: the confirmation digest and the changed_since_confirmed outcome", () => {
  const DIGEST = "ab".repeat(32);

  it("confirmOf keeps the preview's digest, and only a non-empty string", () => {
    const base = { confirm_documents: 2, confirm_passages: 7 };
    expect(confirmOf({ ...base, confirm_digest: DIGEST })).toEqual({
      documents: 2,
      passages: 7,
      digest: DIGEST,
    });
    expect(confirmOf(base)).toEqual({ documents: 2, passages: 7 });
    expect(confirmOf({ ...base, confirm_digest: null })).toEqual({ documents: 2, passages: 7 });
    expect(confirmOf({ ...base, confirm_digest: "" })).toEqual({ documents: 2, passages: 7 });
  });

  it("removes with the digest beside the counts, and without it when there is none", async () => {
    apiMock.mockResolvedValue({ documents: [], by_outcome: {}, earlier_file_steps: [] });
    await removeDocuments(["d1"], { documents: 1, passages: 9, digest: DIGEST });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents/remove", {
      method: "POST",
      body: JSON.stringify({
        doc_ids: ["d1"],
        confirm_documents: 1,
        confirm_passages: 9,
        confirm_digest: DIGEST,
      }),
    });
    apiMock.mockClear();
    await removeDocuments(["d1"], { documents: 1, passages: 9 });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents/remove", {
      method: "POST",
      body: JSON.stringify({ doc_ids: ["d1"], confirm_documents: 1, confirm_passages: 9 }),
    });
  });

  it("directs with the digest of what goes", async () => {
    apiMock.mockResolvedValue({
      doc_id: "n1",
      direction: "discard",
      outcome: "done",
      removal: null,
    });
    await directVersion("n1", {
      direction: "discard",
      seen_old: "o1",
      confirm: { documents: 1, passages: 4, digest: DIGEST },
    });
    expect(apiMock).toHaveBeenCalledWith("/admin/documents/n1/direct", {
      method: "POST",
      body: JSON.stringify({
        direction: "discard",
        seen_old: "o1",
        confirm_documents: 1,
        confirm_passages: 4,
        confirm_digest: DIGEST,
      }),
    });
  });

  it("changed_since_confirmed reads in plain words: not removed, nothing changed, preview again", () => {
    const words = outcomeText("changed_since_confirmed");
    expect(words).toMatch(/^Not removed: it changed after you confirmed/);
    expect(words).toMatch(/preview it again/);
    expect(words).not.toMatch(/_/);
  });

  it("a direction whose removal came back changed_since_confirmed says so (removal_refused, no whole refusal)", async () => {
    apiMock.mockRejectedValueOnce(
      new ApiError(409, "removal_refused", {
        detail: "removal_refused",
        outcome: "removal_refused",
        doc_id: "n1",
        direction: "replace",
        old: "o1",
        audit_id: null,
        removal: {
          refused: null,
          refused_detail: [],
          documents: [{ doc_id: "o1", outcome: "changed_since_confirmed", reason: null }],
          by_outcome: { changed_since_confirmed: 1 },
          earlier_file_steps: [],
        },
      }),
    );
    const out = await directVersion("n1", {
      direction: "replace",
      seen_old: "o1",
      confirm: { documents: 2, passages: 3, digest: DIGEST },
    });
    expect(out).toEqual({
      kind: "refused",
      outcome: "removal_refused",
      text: `${directionOutcomeText("removal_refused")} ${outcomeText("changed_since_confirmed")}`,
      refusal: null,
    });
  });

  it("a review accept refused with changed_since_confirmed reads in plain words", () => {
    const e = new ApiError(
      409,
      "the removal of the stored version was refused: changed_since_confirmed",
    );
    expect(storedVersionOutcomeOfError(e)).toBe("changed_since_confirmed");
    expect(refusalOfError(e)).toBeNull();
    const words = storedVersionOutcomeText("changed_since_confirmed");
    expect(words).toMatch(/^Nothing changed: the stored version changed after you confirmed/);
    expect(words).not.toMatch(/_/);
  });
});
