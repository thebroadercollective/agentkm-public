import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import type { QueueItem } from "../components/ReviewQueue";
import { summarize } from "../components/ReviewQueue";
import { Review } from "./Review";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, api: vi.fn() };
});
import { api } from "../api/client";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const PROVISIONAL: QueueItem = {
  item_id: "prov-1",
  kind: "entity_provisional",
  ref: { surface: "turbine", language: "en" },
  impact: 3.5,
  status: "open",
};

const DIFF_GATE: QueueItem = {
  item_id: "pd-1",
  kind: "page_diff",
  ref: { basis: "diff_gate", page_id: "page-1", claim_set_hash: "hash-1", topic_slug: null },
  impact: 6.0,
  status: "open",
};

const LINT_ITEM: QueueItem = {
  item_id: "pd-2",
  kind: "page_diff",
  ref: { basis: "lint", page_id: "page-2", claim_set_hash: "hash-2", topic_slug: "seals" },
  impact: 5.0,
  status: "open",
};

const ATTR_MERGE: QueueItem = {
  item_id: "am-1",
  kind: "attribute_merge",
  ref: {
    winner_name: "potency vs VX",
    loser_name: "potency_vs_VX",
    arm: "trigram",
    direction: "arbitrary_id_order",
    similarity: 1,
  },
  impact: 4.0,
  status: "open",
};

const ITEMS: QueueItem[] = [PROVISIONAL, DIFF_GATE, LINT_ITEM, ATTR_MERGE];

const REVISIONS = [
  {
    rev: 3,
    claim_set_hash: "old-hash",
    generator_version: "g1",
    diff_flagged: false,
    is_current: true,
    created_at: null,
  },
  {
    rev: 4,
    claim_set_hash: "hash-1",
    generator_version: "g1",
    diff_flagged: true,
    is_current: false,
    created_at: null,
  },
];

const DIFF = {
  page_id: "page-1",
  from_rev: 3,
  to_rev: 4,
  hunks: [{ tag: "replace", a_start: 0, b_start: 0, a: ["old text"], b: ["new text"] }],
};

/** Routes every api() call by path pattern (order matters — most-specific first).
 * The list route is now SERVER-side per-kind: `?kind=<k>` returns only that
 * kind; omitting `kind` (the "all" tab) returns everything. */
function mockApi(opts: { itemsOverride?: QueueItem[] } = {}) {
  const items = opts.itemsOverride ?? ITEMS;
  apiMock.mockImplementation(async (path: unknown) => {
    const p = String(path);
    if (p.startsWith("/admin/review?")) {
      const kind = new URLSearchParams(p.slice(p.indexOf("?") + 1)).get("kind");
      return kind ? items.filter((it) => it.kind === kind) : items;
    }
    if (/\/admin\/review\/[^/]+\/preview$/.test(p)) {
      return { item_id: "x", kind: "entity_provisional", ref: {}, entity: null, sample_claims: [] };
    }
    if (/\/admin\/review\/[^/]+\/decide$/.test(p))
      return { item_id: "x", kind: "x", action: "accept", status: "decided" };
    if (p === "/admin/review/batch") return { decided: ["a", "b"], failed: [] };
    if (/\/pages\/[^/]+\/revisions$/.test(p)) return REVISIONS;
    if (/\/pages\/[^/]+\/diff/.test(p)) return DIFF;
    if (/\/review\/[^/]+\/publish$/.test(p))
      return { item_id: "x", action: "publish", page_id: "page-1", rev: 4 };
    if (/\/review\/[^/]+\/keep$/.test(p))
      return { item_id: "x", action: "keep", status: "decided" };
    throw new Error(`unmocked path: ${p}`);
  });
}

/** The list row's summary text and the ReviewPreview header both render
 * `summarize(item)` — scope to the table to avoid "multiple elements" errors
 * once an item is focused. */
async function table() {
  return within(await screen.findByRole("table"));
}

describe("Review — loading/error/403", () => {
  it("shows a spinner while the queue loads", () => {
    apiMock.mockReturnValue(new Promise(() => {})); // never resolves
    render(<Review />);
    expect(screen.getByRole("status", { name: /Loading review queue/ })).toBeTruthy();
  });

  it("403 renders the admin-required empty state", async () => {
    apiMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Review />);
    expect(await screen.findByText(/Admin access required/)).toBeTruthy();
  });

  it("a non-403 fetch failure surfaces an error message", async () => {
    apiMock.mockRejectedValue(new Error("network down"));
    render(<Review />);
    expect(await screen.findByText(/Review fetch failed: network down/)).toBeTruthy();
  });

  it("an empty queue shows the ReviewQueue empty state", async () => {
    mockApi({ itemsOverride: [] });
    render(<Review />);
    expect(await screen.findByText(/No open items/)).toBeTruthy();
  });
});

describe("Review — tabs", () => {
  it("renders all six kinds plus 'all', with per-kind counts", async () => {
    mockApi();
    render(<Review />);
    await screen.findByRole("tab", { name: /all/ });
    expect(screen.getByRole("tab", { name: /page_diff/ }).textContent).toMatch(/\(2\)/);
    expect(screen.getByRole("tab", { name: /entity_provisional/ }).textContent).toMatch(/\(1\)/);
  });

  it("switching to a kind tab refetches SERVER-side with ?kind=… (gate m1/C2)", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /page_diff/ }));

    // A server-side per-kind fetch is issued (page_diff is now accepted on the
    // list route) — no client-side filtering of a 500-window.
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        expect.stringMatching(/\/admin\/review\?.*kind=page_diff/),
      ),
    );
    // The server-filtered list shows only page_diff rows.
    expect(await (await table()).findByText(summarize(DIFF_GATE))).toBeTruthy();
    await waitFor(async () =>
      expect((await table()).queryByText(summarize(PROVISIONAL))).toBeNull(),
    );
  });
});

describe("Review — busy guard (gate m1)", () => {
  it("a decide in flight blocks a second keypress (no spurious 409)", async () => {
    // The list loads; the focused item's /decide hangs, so `busy` stays true.
    apiMock.mockImplementation(async (path: unknown) => {
      const p = String(path);
      if (p.startsWith("/admin/review?")) return ITEMS;
      if (/\/admin\/review\/[^/]+\/preview$/.test(p)) {
        return {
          item_id: "x",
          kind: "entity_provisional",
          ref: {},
          entity: null,
          sample_claims: [],
        };
      }
      if (/\/admin\/review\/[^/]+\/decide$/.test(p)) return new Promise(() => {}); // never resolves
      throw new Error(`unmocked path: ${p}`);
    });
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));

    const decideCalls = () =>
      apiMock.mock.calls.filter((c) => String(c[0]).endsWith("/decide")).length;

    fireEvent.keyDown(window, { key: "a" }); // first accept — sets busy, hangs
    await waitFor(() => expect(decideCalls()).toBe(1));

    fireEvent.keyDown(window, { key: "a" }); // second press while busy — swallowed
    expect(decideCalls()).toBe(1);
  });
});

describe("Review — non-page_diff preview + decide", () => {
  it("auto-focuses the first item and loads its rich preview", async () => {
    mockApi();
    render(<Review />);
    expect(await screen.findByText(/entity not found/)).toBeTruthy(); // preview mock's entity is null
  });

  it("clicking Accept posts /decide and refreshes", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/admin/review/${PROVISIONAL.item_id}/decide`,
        expect.objectContaining({ method: "POST" }),
      ),
    );
  });

  const STANDS = {
    decision_id: 12,
    kind: "stands",
    message: "Record 12 still stands. To lift it: km graph distinct revoke 12 --actor <name>",
    command: "km graph distinct revoke 12 --actor <name>",
  };

  it("an accept says which record of 'different' still stands, and nothing more where none does", async () => {
    for (const standing of [[STANDS], undefined]) {
      mockApi();
      const routes = apiMock.getMockImplementation()!;
      apiMock.mockImplementation(async (path: string, init?: RequestInit) => {
        const res = await routes(path, init);
        return String(path).endsWith("/decide") && standing
          ? { ...(res as object), standing_records: standing }
          : res;
      });
      const view = render(<Review />);
      await (await table()).findByText(summarize(PROVISIONAL));
      fireEvent.click(screen.getByRole("button", { name: "Accept" }));
      expect(
        await screen.findByText(standing ? `accept applied. ${STANDS.message}` : "accept applied."),
      ).toBeTruthy();
      view.unmount();
    }
  });

  it("a batch names the record an item was sent back for; another failure is only counted", async () => {
    for (const standing of [[STANDS], undefined]) {
      mockApi();
      const routes = apiMock.getMockImplementation()!;
      apiMock.mockImplementation(async (path: string, init?: RequestInit) =>
        path === "/admin/review/batch"
          ? {
              decided: [],
              failed: [
                { item_id: "a", error: "x", ...(standing && { standing_records: standing }) },
              ],
            }
          : routes(path, init),
      );
      const view = render(<Review />);
      await (await table()).findByText(summarize(PROVISIONAL));
      fireEvent.keyDown(window, { key: "x" });
      fireEvent.click(await screen.findByRole("button", { name: /Accept (all|selected|\d)/i }));
      expect(
        await screen.findByText(
          `Batch accept: 0 decided, 1 failed.${standing ? ` ${STANDS.message}` : ""}`,
        ),
      ).toBeTruthy();
      view.unmount();
    }
  });

  it("keyboard 'a' on a focused non-page_diff row decides accept", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.keyDown(window, { key: "a" });
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/admin/review/${PROVISIONAL.item_id}/decide`,
        expect.objectContaining({ body: JSON.stringify({ action: "accept" }) }),
      ),
    );
  });
});

describe("Review — page_diff preview + publish/keep", () => {
  async function focusDiffGate() {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /page_diff/ }));
    await (await table()).findByText(summarize(DIFF_GATE));
  }

  it("renders the side-by-side diff for a diff_gate item", async () => {
    await focusDiffGate();
    expect(await screen.findByText("old text")).toBeTruthy();
    expect(screen.getByText("new text")).toBeTruthy();
  });

  it("Publish new revision posts /review/{id}/publish", async () => {
    await focusDiffGate();
    await screen.findByText("old text");
    fireEvent.click(screen.getByRole("button", { name: "Publish new revision" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/review/${DIFF_GATE.item_id}/publish`,
        expect.objectContaining({ method: "POST" }),
      ),
    );
  });

  it("keyboard 'a' on a focused page_diff row publishes, not the generic decide", async () => {
    await focusDiffGate();
    await screen.findByText("old text");
    fireEvent.keyDown(window, { key: "a" });
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/review/${DIFF_GATE.item_id}/publish`,
        expect.anything(),
      ),
    );
    expect(apiMock).not.toHaveBeenCalledWith(
      `/admin/review/${DIFF_GATE.item_id}/decide`,
      expect.anything(),
    );
  });

  it("Keep prior posts /review/{id}/keep", async () => {
    await focusDiffGate();
    await screen.findByText("old text");
    fireEvent.click(screen.getByRole("button", { name: "Keep prior" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/review/${DIFF_GATE.item_id}/keep`,
        expect.objectContaining({ method: "POST" }),
      ),
    );
  });

  // OI-94: an overview_degraded item files NO revision (synth/revision.py), but
  // Review.tsx routed only basis==='lint' down the no-revision branch — so it hit
  // the revision fetch and got "the flagged revision is no longer available … may
  // already have been published or superseded", which reads as "already resolved".
  it("an overview_degraded item takes the no-revision branch and never fetches revisions", async () => {
    const OVERVIEW: QueueItem = {
      item_id: "pd-3",
      kind: "page_diff",
      ref: {
        basis: "overview_degraded",
        page_id: "page-3",
        claim_set_hash: "hash-3",
        topic_slug: "pumps",
      },
      impact: 4.0,
      status: "open",
    };
    mockApi({ itemsOverride: [PROVISIONAL, OVERVIEW] });
    render(<Review />);
    fireEvent.click((await table()).getByText(summarize(OVERVIEW)));
    expect(await screen.findByText(/overflowed the model window/)).toBeTruthy();
    expect(screen.queryByText(/no longer available/)).toBeNull();
    expect(apiMock.mock.calls.some((c) => /\/pages\/page-3\/revisions/.test(String(c[0])))).toBe(
      false,
    );
    // Publish must stay disabled — publishing would 422.
    expect(
      (screen.getByRole("button", { name: "Publish new revision" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("a lint-basis item shows the 422 remedy message without fetching revisions", async () => {
    await focusDiffGate();
    fireEvent.click((await table()).getByText(summarize(LINT_ITEM)));
    expect(await screen.findByText(/Publishing would return 422/)).toBeTruthy();
    expect(apiMock).not.toHaveBeenCalledWith(expect.stringMatching(/\/pages\/page-2\/revisions/));
  });

  // Finding #13: the keyboard 'a'/Enter path must mirror ReviewPreview's
  // publishDisabled (ReviewPreview.tsx:205) — a lint-basis item (no
  // publishable revision) and a still-loading diff_gate item (diff not
  // fetched yet) must not be publishable from the keyboard either.
  it("keyboard 'a' on a focused lint-basis item does not publish (would 422)", async () => {
    await focusDiffGate();
    fireEvent.click((await table()).getByText(summarize(LINT_ITEM)));
    await screen.findByText(/Publishing would return 422/);
    fireEvent.keyDown(window, { key: "a" });
    expect(apiMock).not.toHaveBeenCalledWith(
      `/review/${LINT_ITEM.item_id}/publish`,
      expect.anything(),
    );
  });

  it("keyboard 'a' on a still-loading diff_gate item does not publish before the diff loads", async () => {
    // /pages/*/revisions hangs, so diffArtifact stays { status: "loading" }.
    apiMock.mockImplementation(async (path: unknown) => {
      const p = String(path);
      if (p.startsWith("/admin/review?")) {
        const kind = new URLSearchParams(p.slice(p.indexOf("?") + 1)).get("kind");
        return kind ? ITEMS.filter((it) => it.kind === kind) : ITEMS;
      }
      if (/\/admin\/review\/[^/]+\/preview$/.test(p)) {
        return {
          item_id: "x",
          kind: "entity_provisional",
          ref: {},
          entity: null,
          sample_claims: [],
        };
      }
      if (/\/pages\/[^/]+\/revisions$/.test(p)) return new Promise(() => {}); // never resolves
      if (/\/review\/[^/]+\/publish$/.test(p))
        return { item_id: "x", action: "publish", page_id: "page-1", rev: 4 };
      throw new Error(`unmocked path: ${p}`);
    });
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /page_diff/ }));
    await (await table()).findByText(summarize(DIFF_GATE));

    fireEvent.keyDown(window, { key: "a" });
    expect(apiMock).not.toHaveBeenCalledWith(
      `/review/${DIFF_GATE.item_id}/publish`,
      expect.anything(),
    );
  });
});

describe("Review — isAdmin=false (delegated reviewer, M9 amendment D-IMPL-66)", () => {
  it("fetches kind=page_diff only, never 'all' or another kind", async () => {
    mockApi();
    render(<Review isAdmin={false} />);
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        expect.stringMatching(/\/admin\/review\?.*kind=page_diff/),
      ),
    );
    // Only ever the page_diff-filtered request — never a bare/other-kind one.
    for (const call of apiMock.mock.calls) {
      const p = String(call[0]);
      if (p.startsWith("/admin/review?")) expect(p).toMatch(/kind=page_diff/);
    }
  });

  it("renders 'Page reviews' heading with no kind tab bar (only one implicit kind)", async () => {
    mockApi();
    render(<Review isAdmin={false} />);
    expect(await screen.findByRole("heading", { name: "Page reviews" })).toBeTruthy();
    expect(screen.queryByRole("tablist")).toBeNull();
  });

  it("shows only page_diff rows, never the entity_provisional row", async () => {
    mockApi();
    render(<Review isAdmin={false} />);
    expect(await (await table()).findByText(summarize(DIFF_GATE))).toBeTruthy();
    expect((await table()).queryByText(summarize(PROVISIONAL))).toBeNull();
  });

  it("publish/keep still work for a delegated reviewer", async () => {
    mockApi();
    render(<Review isAdmin={false} />);
    await (await table()).findByText(summarize(DIFF_GATE));
    fireEvent.click((await table()).getByText(summarize(DIFF_GATE)));
    await screen.findByText("old text");
    fireEvent.click(screen.getByRole("button", { name: "Publish new revision" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/review/${DIFF_GATE.item_id}/publish`,
        expect.objectContaining({ method: "POST" }),
      ),
    );
  });

  it("403 renders reviewer-inclusive copy, not 'Admin access required'", async () => {
    apiMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Review isAdmin={false} />);
    expect(await screen.findByText(/Reviewer access required/)).toBeTruthy();
    expect(screen.queryByText(/Admin access required/)).toBeNull();
  });
});

describe("Review — isAdmin default (true) is unaffected", () => {
  it("still renders all six tabs and 'Review queue' when isAdmin is omitted", async () => {
    mockApi();
    render(<Review />);
    await screen.findByRole("tab", { name: /all/ });
    expect(screen.getByRole("heading", { name: "Review queue" })).toBeTruthy();
  });
});

describe("Review — attribute_merge (OI-130)", () => {
  it("offers an attribute_merge tab that fetches server-side with ?kind=attribute_merge", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /attribute_merge/ }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        expect.stringMatching(/\/admin\/review\?.*kind=attribute_merge/),
      ),
    );
    expect(await (await table()).findByText(summarize(ATTR_MERGE))).toBeTruthy();
  });

  it("attribute_merge rows cannot be selected for batch (checkbox disabled)", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /attribute_merge/ }));
    await (await table()).findByText(summarize(ATTR_MERGE));
    const checkbox = screen.getByLabelText(`select ${ATTR_MERGE.item_id}`) as HTMLInputElement;
    expect(checkbox.disabled).toBe(true);
  });

  it("Accept with the swap toggle posts swap_winner=true", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /attribute_merge/ }));
    await (await table()).findByText(summarize(ATTR_MERGE));

    fireEvent.click(screen.getByLabelText(/swap winner/));
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/admin/review/${ATTR_MERGE.item_id}/decide`,
        expect.objectContaining({
          body: JSON.stringify({ action: "accept", swap_winner: true }),
        }),
      ),
    );
  });

  it("keyboard accept with NO swap posts the ref's direction unchanged", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /attribute_merge/ }));
    await (await table()).findByText(summarize(ATTR_MERGE));

    fireEvent.keyDown(window, { key: "m" });
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/admin/review/${ATTR_MERGE.item_id}/decide`,
        expect.objectContaining({ body: JSON.stringify({ action: "accept" }) }),
      ),
    );
  });

  it("keyboard accept HONOURS a checked swap toggle (never merges against the checkbox)", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /attribute_merge/ }));
    await (await table()).findByText(summarize(ATTR_MERGE));

    fireEvent.click(screen.getByLabelText(/swap winner/));
    fireEvent.keyDown(window, { key: "a" });
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        `/admin/review/${ATTR_MERGE.item_id}/decide`,
        expect.objectContaining({
          body: JSON.stringify({ action: "accept", swap_winner: true }),
        }),
      ),
    );
  });

  it("keyboard x cannot batch-select an attribute_merge row", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /attribute_merge/ }));
    await (await table()).findByText(summarize(ATTR_MERGE));

    fireEvent.keyDown(window, { key: "x" });
    const checkbox = screen.getByLabelText(`select ${ATTR_MERGE.item_id}`) as HTMLInputElement;
    expect(checkbox.checked).toBe(false);
  });
});

describe("Review — batch", () => {
  it("selecting items shows a consequence preview list and Accept all posts /admin/review/batch", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByLabelText(`select ${PROVISIONAL.item_id}`));
    expect(screen.getByText("1 selected")).toBeTruthy();
    // The batch bar's consequence preview lists the selected item's summary
    // (in addition to the row + the focused-item preview header).
    expect(screen.getAllByText(summarize(PROVISIONAL)).length).toBeGreaterThanOrEqual(2);

    fireEvent.click(screen.getByRole("button", { name: "Accept all" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        "/admin/review/batch",
        expect.objectContaining({
          body: JSON.stringify({ item_ids: [PROVISIONAL.item_id], action: "accept" }),
        }),
      ),
    );
  });

  it("page_diff rows cannot be selected for batch (checkbox disabled)", async () => {
    mockApi();
    render(<Review />);
    await (await table()).findByText(summarize(PROVISIONAL));
    fireEvent.click(screen.getByRole("tab", { name: /page_diff/ }));
    await (await table()).findByText(summarize(DIFF_GATE));
    const checkbox = screen.getByLabelText(`select ${DIFF_GATE.item_id}`) as HTMLInputElement;
    expect(checkbox.disabled).toBe(true);
  });
});
