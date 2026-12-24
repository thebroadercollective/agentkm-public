// K3 L6 FULL review finding m-10, handed to W11-DEL DEL-7: a corpus {new, old} document-supersession item ("a newer
// version of a stored document") is ACCEPTED as a directed replace (PLAN-W11DEL AL-6.6, DESIGN-W11DEL r1 A46.2): the
// accept removes the stored version, so the SPA asks once and sends the two counts it showed (confirm_documents,
// confirm_passages; the route answers 422 without them), and renders the route's 409s in plain words (removal
// switched off, a stale item, a held version that may not be rejected). Synthetic ids and counts only.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import { setRequestScope } from "../api/scope";
import type { VersionReplacePreview } from "../api/types";
import type { QueueItem } from "../components/ReviewQueue";
import { ReviewPreview } from "../components/ReviewPreview";
import { StaticScopeProvider } from "../components/scope/ScopeContext";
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
  setRequestScope("corpus");
});

const VERSION: QueueItem = {
  item_id: "ver-1",
  kind: "supersession",
  ref: { new: "doc-new", old: "doc-old" },
  impact: 9,
  status: "open",
};

const CLAIM_SUPERSESSION: QueueItem = {
  item_id: "sup-1",
  kind: "supersession",
  ref: { basis: "doc_version", winner_claim_id: "c-w", loser_claim_id: "c-l" },
  impact: 1,
  status: "open",
};

const REPLACE: VersionReplacePreview = {
  new: "doc-new",
  old: "doc-old",
  held: true,
  old_exists: true,
  confirm_documents: 2,
  confirm_passages: 17,
  facts: 40,
  relations: 6,
  pages_touched: 3,
};

interface Opts {
  items?: QueueItem[];
  replace?: VersionReplacePreview | null;
  decide?: (body: Record<string, unknown>) => unknown;
}

function mockApi(opts: Opts = {}) {
  const items = opts.items ?? [VERSION, CLAIM_SUPERSESSION];
  apiMock.mockImplementation(async (path: unknown, init?: unknown) => {
    const p = String(path);
    if (p.startsWith("/admin/review?")) return items;
    const pm = /\/admin\/review\/([^/]+)\/preview$/.exec(p);
    if (pm) {
      const item = items.find((it) => it.item_id === pm[1]);
      const base = { item_id: pm[1], kind: "supersession", ref: item?.ref ?? {}, poles: [] };
      if (pm[1] === VERSION.item_id && opts.replace !== null) {
        return { ...base, replace: opts.replace ?? REPLACE };
      }
      return base;
    }
    if (/\/admin\/review\/[^/]+\/decide$/.test(p)) {
      const body = JSON.parse(String((init as { body?: string } | undefined)?.body ?? "{}"));
      if (opts.decide) return opts.decide(body);
      return { item_id: "x", kind: "supersession", action: body.action, status: "decided" };
    }
    throw new Error(`unmocked path: ${p}`);
  });
}

function decideCalls() {
  return apiMock.mock.calls.filter((c) => String(c[0]).endsWith("/decide"));
}

function previewCalls(itemId: string) {
  return apiMock.mock.calls.filter((c) => String(c[0]) === `/admin/review/${itemId}/preview`);
}

async function openVersion(ui: ReactElement = <Review />) {
  render(ui);
  await screen.findByRole("table");
  // the version item is first (highest impact) and is focused on load; its preview names what goes
  await screen.findByText(/Accepting replaces the stored version/);
}

describe("a newer version of a stored document in the review queue (m-10)", () => {
  it("the preview says what accepting removes, with the counts the accept will confirm", async () => {
    mockApi();
    await openVersion();
    const body = screen.getByTestId("version-replace");
    expect(body.textContent).toMatch(/2 documents/);
    expect(body.textContent).toMatch(/17 passages/);
    expect(body.textContent).toMatch(/40 facts/);
    expect(body.textContent).toMatch(/3 published pages/);
  });

  it("Accept asks once; confirming posts the two counts the admin was shown", async () => {
    mockApi();
    await openVersion();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    expect(dialog.textContent).toMatch(/2 documents with 17 passages/);
    expect(decideCalls()).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    await waitFor(() => expect(decideCalls()).toHaveLength(1));
    expect(decideCalls()[0]).toEqual([
      "/admin/review/ver-1/decide",
      {
        method: "POST",
        body: JSON.stringify({ action: "accept", confirm_documents: 2, confirm_passages: 17 }),
      },
    ]);
    expect(await screen.findByText(/Replaced: the stored version was removed/)).toBeTruthy();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("Cancel posts nothing", async () => {
    mockApi();
    await openVersion();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(decideCalls()).toHaveLength(0);
  });

  it("the keyboard accept opens the same confirmation, never a bare accept", async () => {
    mockApi();
    await openVersion();
    fireEvent.keyDown(window, { key: "a" });
    expect(await screen.findByRole("dialog", { name: "Replace the stored version" })).toBeTruthy();
    expect(decideCalls()).toHaveLength(0);
  });

  it("409 removal_disabled reads in plain words; the item stays open and the dialog says nothing changed", async () => {
    mockApi({
      decide: () => {
        throw new ApiError(409, "the removal of the stored version was refused: removal_disabled", {
          detail: "the removal of the stored version was refused: removal_disabled",
        });
      },
    });
    await openVersion();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    const msg = await within(dialog).findByText(/Removal is switched off on this server/);
    expect(msg.textContent).toMatch(/Nothing was removed/);
    expect(dialog.textContent).not.toMatch(/removal_disabled/);
    expect(screen.queryByText(/Replaced:/)).toBeNull();
  });

  it("409 naming the stored version's own outcome (busy) reads in plain words, no token (REVIEW-DEL7 m-5)", async () => {
    mockApi({
      decide: () => {
        throw new ApiError(409, "the removal of the stored version was refused: busy", {
          detail: "the removal of the stored version was refused: busy",
        });
      },
    });
    await openVersion();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(
      await within(dialog).findByText(/Nothing changed: a job of the stored version is running/),
    ).toBeTruthy();
    expect(dialog.textContent).not.toMatch(/refused: busy/);
    expect(screen.queryByText(/Replaced:/)).toBeNull();
  });

  it("a stale accept (the item changed) says so and reads the preview again", async () => {
    mockApi({
      decide: () => {
        throw new ApiError(
          409,
          "the stored version is no longer the one the item names: read the item again",
        );
      },
    });
    await openVersion();
    const before = previewCalls("ver-1").length;
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(await within(dialog).findByText(/read the item again/)).toBeTruthy();
    await waitFor(() => expect(previewCalls("ver-1").length).toBeGreaterThan(before));
  });

  it("a stale confirmation (the counts moved) says so in plain words", async () => {
    mockApi({
      decide: () => {
        throw new ApiError(
          409,
          "the removal of the stored version was refused: stale_confirmation",
        );
      },
    });
    await openVersion();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(await within(dialog).findByText(/counts you confirmed no longer hold/)).toBeTruthy();
  });

  it("a stale confirmation: the refused counts leave the dialog until the preview is read again (REVIEW-DEL7 m-3)", async () => {
    let previews = 0;
    let release: (v: unknown) => void = () => {};
    apiMock.mockImplementation(async (path: unknown) => {
      const p = String(path);
      if (p.startsWith("/admin/review?")) return [VERSION];
      if (p === "/admin/review/ver-1/preview") {
        previews += 1;
        const out = {
          item_id: "ver-1",
          kind: "supersession",
          ref: VERSION.ref,
          poles: [],
          replace: REPLACE,
        };
        if (previews === 1) return out;
        return new Promise((r) => {
          release = () => r({ ...out, replace: { ...REPLACE, confirm_passages: 18 } });
        });
      }
      if (p.endsWith("/decide"))
        throw new ApiError(
          409,
          "the removal of the stored version was refused: stale_confirmation",
        );
      throw new Error(`unmocked path: ${p}`);
    });
    await openVersion();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(await within(dialog).findByText(/counts you confirmed no longer hold/)).toBeTruthy();
    await waitFor(() => expect(previews).toBe(2));
    expect(
      (
        within(dialog).getByRole("button", {
          name: "Replace the stored version",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(within(dialog).queryByTestId("replace-confirm-values")).toBeNull();
    await act(async () => release(undefined));
    expect(within(dialog).getByTestId("replace-confirm-values").textContent).toMatch(/18 passages/);
  });

  it("a replace preview without its two counts confirms nothing (REVIEW-DEL7 m-4)", async () => {
    mockApi({
      replace: { ...REPLACE, confirm_passages: undefined as unknown as number },
    });
    await openVersion();
    expect((screen.getByRole("button", { name: "Accept" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    fireEvent.keyDown(window, { key: "a" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(decideCalls()).toHaveLength(0);
  });

  it("a HELD version: Reject is disabled with the reason, and the keyboard reject posts nothing", async () => {
    mockApi();
    await openVersion();
    const reject = screen.getByRole("button", { name: "Reject" }) as HTMLButtonElement;
    expect(reject.disabled).toBe(true);
    expect(screen.getByText(/A held newer version is not rejected/)).toBeTruthy();
    fireEvent.keyDown(window, { key: "s" });
    await new Promise((r) => setTimeout(r, 20));
    expect(decideCalls()).toHaveLength(0);
  });

  it("a version that is NOT held is rejected as today (no counts)", async () => {
    mockApi({ replace: { ...REPLACE, held: false } });
    await openVersion();
    const reject = screen.getByRole("button", { name: "Reject" }) as HTMLButtonElement;
    expect(reject.disabled).toBe(false);
    fireEvent.click(reject);
    await waitFor(() => expect(decideCalls()).toHaveLength(1));
    expect(decideCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ action: "reject" }),
    });
  });

  it("the stored version already gone: the confirmation says nothing is removed", async () => {
    mockApi({
      replace: { ...REPLACE, old_exists: false, confirm_documents: 0, confirm_passages: 0 },
    });
    render(<Review />);
    await screen.findByText(/The stored version is already gone/);
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    expect(dialog.textContent).toMatch(/removes nothing/);
    fireEvent.click(within(dialog).getByRole("button", { name: "Let the newer version in" }));
    await waitFor(() => expect(decideCalls()).toHaveLength(1));
    expect(decideCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ action: "accept", confirm_documents: 0, confirm_passages: 0 }),
    });
  });

  it("a server that cannot show what accepting removes (no `replace`): Accept is disabled with a plain reason", async () => {
    mockApi({ replace: null });
    render(<Review />);
    expect(await screen.findByText(/cannot show what accepting would remove/)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Accept" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    fireEvent.keyDown(window, { key: "a" });
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(decideCalls()).toHaveLength(0);
  });

  it("the row cannot join a batch: its checkbox is disabled and x selects nothing", async () => {
    mockApi();
    await openVersion();
    const box = screen.getByRole("checkbox", { name: "select ver-1" }) as HTMLInputElement;
    expect(box.disabled).toBe(true);
    expect(box.title).toMatch(/one at a time/);
    fireEvent.keyDown(window, { key: "x" });
    expect(screen.queryByText(/selected/)).toBeNull();
  });

  it("its summary names a newer version of a stored document", async () => {
    mockApi();
    await openVersion();
    expect(
      within(screen.getByRole("table")).getByText("newer version of a stored document"),
    ).toBeTruthy();
  });

  it("control: a claim-level supersession accepts as today, with no confirmation and no counts", async () => {
    mockApi({ items: [CLAIM_SUPERSESSION] });
    render(<Review />);
    await screen.findByRole("table");
    await waitFor(() => expect(previewCalls("sup-1").length).toBe(1));
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(decideCalls()).toHaveLength(1));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(decideCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ action: "accept" }),
    });
  });

  it("control: in scope mine the owner's own version item keeps its path (a plain accept)", async () => {
    mockApi({ items: [VERSION], replace: null });
    render(
      <StaticScopeProvider scope="mine">
        <Review />
      </StaticScopeProvider>,
    );
    await screen.findByRole("table");
    await waitFor(() => expect(previewCalls("ver-1").length).toBe(1));
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(decideCalls()).toHaveLength(1));
    expect(decideCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ action: "accept" }),
    });
  });

  it("control: in scope mine the owner's own version item keeps today's summary words (REVIEW-DEL7 m-1)", async () => {
    mockApi({ items: [VERSION], replace: null });
    render(
      <StaticScopeProvider scope="mine">
        <Review />
      </StaticScopeProvider>,
    );
    const table = await screen.findByRole("table");
    expect(within(table).getByText("supersede (?)")).toBeTruthy();
    expect(screen.queryByText(/newer version of a stored document/)).toBeNull();
  });
});

describe("the version item's preview is its own", () => {
  it("while the preview of the previous item is still shown, Accept waits and nothing is named", () => {
    render(
      <ReviewPreview
        item={VERSION}
        preview={{ item_id: "other", kind: "supersession", ref: {}, replace: REPLACE }}
        busy={false}
        onDecide={() => {}}
        onPublish={() => {}}
        onKeep={() => {}}
      />,
    );
    expect(screen.getByRole("status", { name: /Loading preview/ })).toBeTruthy();
    expect(screen.queryByTestId("version-replace")).toBeNull();
    expect((screen.getByRole("button", { name: "Accept" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });
});

// OI-1260: the accept sends the preview's id-set digest back beside the two counts (only when the preview carries one:
// the m-10 test above is the older server's body, unchanged), and a stored version that changed under its locks reads
// in plain words, after which the preview is read again.
describe("OI-1260: the version accept's digest and the changed_since_confirmed refusal", () => {
  const DIGEST = "cd".repeat(32);

  it("confirming posts the two counts and the digest the admin was shown", async () => {
    mockApi({ replace: { ...REPLACE, confirm_digest: DIGEST } });
    await openVersion();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    await waitFor(() => expect(decideCalls()).toHaveLength(1));
    expect(decideCalls()[0]).toEqual([
      "/admin/review/ver-1/decide",
      {
        method: "POST",
        body: JSON.stringify({
          action: "accept",
          confirm_documents: 2,
          confirm_passages: 17,
          confirm_digest: DIGEST,
        }),
      },
    ]);
  });

  it("409 changed_since_confirmed reads in plain words, no token, and the preview is read again", async () => {
    const detail = "the removal of the stored version was refused: changed_since_confirmed";
    mockApi({
      replace: { ...REPLACE, confirm_digest: DIGEST },
      decide: () => {
        throw new ApiError(409, detail, { detail });
      },
    });
    await openVersion();
    const before = previewCalls("ver-1").length;
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    const dialog = await screen.findByRole("dialog", { name: "Replace the stored version" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(
      await within(dialog).findByText(
        /Nothing changed: the stored version changed after you confirmed/,
      ),
    ).toBeTruthy();
    expect(dialog.textContent).not.toMatch(/changed_since_confirmed/);
    expect(screen.queryByText(/Replaced:/)).toBeNull();
    await waitFor(() => expect(previewCalls("ver-1").length).toBeGreaterThan(before));
  });
});
