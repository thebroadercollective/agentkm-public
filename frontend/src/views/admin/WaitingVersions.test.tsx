// W11-DEL DEL-7: the held-version choice (rulings R-147-70, R-147-74: nothing is replaced by machine; the admin
// directs each newer version, REPLACE by default, KEEP BESIDE or DISCARD; km.removal.versions.direct_version). One
// choice per version on the admin's screen, one confirmation showing what goes, the stored version the admin SAW sent
// with it. A direction the server refuses (removal switched off, a stored version gone) is disabled with its reason.
// The fixtures are DEL-6's route shapes (the list read with held=true, each row's `waiting`; a direction not done is a
// 409 / 503 whose body names the outcome). Synthetic titles, ids and counts only.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type {
  AdminDocument,
  RemovalPreview,
  RemovalSettings,
  VersionDirectionResult,
  WaitingInfo,
} from "../../api/types";
import { WaitingVersions } from "./WaitingVersions";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn() };
});
import { api } from "../../api/client";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const ON: RemovalSettings = { enabled: true, max_batch: 25, pending_rules: [] };
const OFF: RemovalSettings = { enabled: false, max_batch: 25, pending_rules: [] };

/** A list row of GET /admin/documents?held=true: a newer version with its `waiting`. */
function waitingRow(doc_id: string, title: string, w: Partial<WaitingInfo>): AdminDocument {
  return {
    doc_id,
    filename: null,
    title,
    status: "intake",
    source_type: "md",
    language: "en",
    ingested_at: "2026-12-10T10:00:00+00:00",
    passages: 0,
    supersedes: null,
    version_kept_of: null,
    waiting: {
      old: null,
      held: true,
      item_id: `item-${doc_id}`,
      overtaken: false,
      arrived: "2026-12-10T10:00:00+00:00",
      ...w,
    },
  };
}

const HELD = waitingRow("new-1", "Synthetic spec v2", { old: "old-1", held: true });
const PROCESSED = waitingRow("new-2", "Synthetic memo v2", { old: "old-2", held: false });
const ORPHAN = waitingRow("new-3", "Synthetic sheet v2", { old: null, held: true });

/** The stored versions' labels, as the document list showed them. */
const LABELS: Record<string, string> = {
  "old-1": "Synthetic spec v1",
  "old-2": "Synthetic memo v1",
};
const labelOf = (id: string) => LABELS[id] ?? id;

const previewOf = (id: string, documents = 1, passages = 9): RemovalPreview => ({
  documents: [
    {
      doc_id: id,
      exists: true,
      unit: [id],
      passages,
      facts: 20,
      relations: 3,
      pages_touched: 2,
      entities_touched: 4,
      running_jobs: 0,
      queued_jobs: 0,
    },
  ],
  confirm_documents: documents,
  confirm_passages: passages,
  removal: ON,
});

/** A direction's answer as DEL-6 builds it (direction_json); a not-done outcome is thrown as its 409 / 503. */
function answer(
  docId: string,
  body: Record<string, unknown>,
  outcome: VersionDirectionResult["outcome"],
  over: Partial<VersionDirectionResult> = {},
): VersionDirectionResult {
  return {
    doc_id: docId,
    direction: body.direction as VersionDirectionResult["direction"],
    outcome,
    old: (body.seen_old as string | null) ?? null,
    audit_id: outcome === "done" ? 11 : null,
    removal: null,
    ...over,
  };
}

function notDone(status: number, a: VersionDirectionResult): ApiError {
  return new ApiError(status, a.outcome, { detail: a.outcome, ...a });
}

interface Opts {
  versions?: AdminDocument[] | (() => AdminDocument[]);
  versionsError?: unknown;
  direct?: (docId: string, body: Record<string, unknown>) => unknown;
}

function route(opts: Opts = {}) {
  apiMock.mockImplementation(async (path: unknown, init?: unknown) => {
    const p = String(path);
    const body = JSON.parse(String((init as { body?: string } | undefined)?.body ?? "{}"));
    if (p === "/admin/documents?limit=500&offset=0&held=true") {
      if (opts.versionsError) throw opts.versionsError;
      const v = (typeof opts.versions === "function" ? opts.versions() : opts.versions) ?? [
        HELD,
        PROCESSED,
      ];
      return { documents: v, total: v.length, offset: 0, limit: 500, removal: ON };
    }
    if (p === "/admin/documents/preview") return previewOf(String(body.doc_ids[0]));
    const m = /^\/admin\/documents\/([^/]+)\/direct$/.exec(p);
    if (m) {
      if (opts.direct) return opts.direct(m[1], body);
      return answer(m[1], body, "done");
    }
    throw new Error(`unmocked path: ${p}`);
  });
}

function directCalls() {
  return apiMock.mock.calls.filter((c) => /\/direct$/.test(String(c[0])));
}

function previewCalls() {
  return apiMock.mock.calls.filter((c) => String(c[0]) === "/admin/documents/preview");
}

async function row(label: string) {
  const list = await screen.findByRole("list", { name: "Waiting versions" });
  const item = within(list)
    .getAllByRole("listitem")
    .find((li) => li.textContent?.includes(label));
  if (!item) throw new Error(`no row ${label}`);
  return item;
}

function choose(item: HTMLElement, name: RegExp) {
  fireEvent.click(within(item).getByRole("radio", { name }));
}

async function direct(item: HTMLElement) {
  fireEvent.click(within(item).getByRole("button", { name: "Direct…" }));
  return screen.findByRole("dialog", { name: "Direct the newer version" });
}

describe("versions that wait for an admin's direction (DEL-7, R-147-70)", () => {
  it("lists each waiting version with the stored version it would replace", async () => {
    route();
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    expect(await screen.findByRole("heading", { name: /Waiting versions \(2\)/ })).toBeTruthy();
    const held = await row("Synthetic spec v2");
    expect(held.textContent).toMatch(/newer version of Synthetic spec v1/);
    expect(within(held).getByText("held")).toBeTruthy();
    const processed = await row("Synthetic memo v2");
    expect(within(processed).getByText("already processed")).toBeTruthy();
  });

  it("REPLACE is the default: the confirmation previews the STORED version and posts the counts and the version seen", async () => {
    const changed = vi.fn();
    route();
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={changed} />);
    const item = await row("Synthetic spec v2");
    expect((within(item).getByRole("radio", { name: /Replace/ }) as HTMLInputElement).checked).toBe(
      true,
    );
    const dialog = await direct(item);
    await waitFor(() => expect(dialog.textContent).toMatch(/1 document with 9 passages/));
    expect(previewCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ doc_ids: ["old-1"] }),
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    await waitFor(() => expect(directCalls()).toHaveLength(1));
    expect(directCalls()[0]).toEqual([
      "/admin/documents/new-1/direct",
      {
        method: "POST",
        body: JSON.stringify({
          direction: "replace",
          seen_old: "old-1",
          confirm_documents: 1,
          confirm_passages: 9,
        }),
      },
    ]);
    expect(await screen.findByText(/Replaced: the stored version was removed/)).toBeTruthy();
    expect(changed).toHaveBeenCalled();
  });

  it("a done REPLACE whose stored version's files are not removed yet says so (REVIEW-DEL7-wire m-3)", async () => {
    const step = (state: string) => ({
      state,
      removed: {},
      error: state === "done" ? null : "OSError",
      problems: [],
      problem_count: 0,
      resubmitted: false,
      raw_missing: false,
      audit_id: null,
    });
    route({
      direct: (docId, body) =>
        answer(docId, body, "done", {
          removal: {
            refused: null,
            refused_detail: [],
            documents: [
              {
                doc_id: "old-1",
                outcome: "removed",
                sha256: null,
                counts: {},
                parent: null,
                files: step("pending") as never,
                audit_id: 12,
                reason: null,
              },
            ],
            by_outcome: { removed: 1 },
            earlier_file_steps: [],
          },
        }),
    });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const dialog = await direct(await row("Synthetic spec v2"));
    await waitFor(() => expect(dialog.textContent).toMatch(/1 document with 9 passages/));
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(
      await screen.findByText(
        /Replaced: the stored version was removed.*Its files: some of its files are not removed yet/,
      ),
    ).toBeTruthy();
  });

  it("KEEP BESIDE removes nothing: no preview, no counts", async () => {
    route();
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic spec v2");
    choose(item, /Keep beside/);
    const dialog = await direct(item);
    expect(dialog.textContent).toMatch(/nothing is removed/);
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep both" }));
    await waitFor(() => expect(directCalls()).toHaveLength(1));
    expect(previewCalls()).toHaveLength(0);
    expect(directCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ direction: "keep_beside", seen_old: "old-1" }),
    });
    expect(await screen.findByText(/Kept both/)).toBeTruthy();
  });

  it("DISCARD previews the NEWER version and posts its counts", async () => {
    route();
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic spec v2");
    choose(item, /Discard/);
    const dialog = await direct(item);
    await waitFor(() => expect(dialog.textContent).toMatch(/the stored version stays/));
    expect(previewCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ doc_ids: ["new-1"] }),
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Discard the newer version" }));
    await waitFor(() => expect(directCalls()).toHaveLength(1));
    expect(JSON.parse(String((directCalls()[0][1] as { body: string }).body))).toEqual({
      direction: "discard",
      seen_old: "old-1",
      confirm_documents: 1,
      confirm_passages: 9,
    });
  });

  it("removal switched off: the versions are listed and NO direction is offered, keep beside included (REVIEW-DEL7 m-2)", async () => {
    route({ versions: [HELD, ORPHAN] });
    render(<WaitingVersions removal={OFF} labelOf={labelOf} onChanged={() => {}} />);
    for (const label of ["Synthetic spec v2", "Synthetic sheet v2"]) {
      const item = await row(label);
      for (const name of [/Replace/, /Keep beside/, /Discard/]) {
        const radio = within(item).getByRole("radio", { name }) as HTMLInputElement;
        expect(radio.disabled).toBe(true);
        expect(radio.checked).toBe(false);
      }
      expect(
        (within(item).getByRole("button", { name: "Direct…" }) as HTMLButtonElement).disabled,
      ).toBe(true);
      expect(item.textContent).toMatch(/Removal is switched off on this server/);
    }
    expect(directCalls()).toHaveLength(0);
    expect(previewCalls()).toHaveLength(0);
  });

  it("the stored version is gone: Keep beside is disabled; Replace lets the newer version in and removes nothing", async () => {
    route({ versions: [ORPHAN] });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic sheet v2");
    expect(item.textContent).toMatch(/its stored version is gone/);
    expect(
      (within(item).getByRole("radio", { name: /Keep beside/ }) as HTMLInputElement).disabled,
    ).toBe(true);
    const dialog = await direct(item);
    fireEvent.click(within(dialog).getByRole("button", { name: "Let the newer version in" }));
    await waitFor(() => expect(directCalls()).toHaveLength(1));
    expect(previewCalls()).toHaveLength(0);
    expect(directCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ direction: "replace", seen_old: null }),
    });
  });

  it("an already-processed version cannot be discarded here (the reason says where)", async () => {
    route();
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic memo v2");
    expect(
      (within(item).getByRole("radio", { name: /Discard/ }) as HTMLInputElement).disabled,
    ).toBe(true);
    expect(item.textContent).toMatch(/already processed: remove it from the document list instead/);
  });

  it("a direction that did not happen (stale) reads plainly and the list is read again", async () => {
    let reads = 0;
    route({
      versions: () => {
        reads += 1;
        return [HELD];
      },
      direct: (id, body) => {
        throw notDone(409, { ...answer(id, body, "stale"), waiting: HELD.waiting });
      },
    });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic spec v2");
    choose(item, /Keep beside/);
    const dialog = await direct(item);
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep both" }));
    expect(await within(dialog).findByText(/read the list again/)).toBeTruthy();
    await waitFor(() => expect(reads).toBeGreaterThan(1));
    expect(
      (within(dialog).getByRole("button", { name: "Keep both" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("stale counts in a direction: the preview is read again and the NEW counts are posted (REVIEW-DEL7 m-3)", async () => {
    let previews = 0;
    let directs = 0;
    const bodies: Record<string, unknown>[] = [];
    apiMock.mockImplementation(async (path: unknown, init?: unknown) => {
      const p = String(path);
      const body = JSON.parse(String((init as { body?: string } | undefined)?.body ?? "{}"));
      if (p.includes("held=true")) return { documents: [HELD], total: 1, removal: ON };
      if (p === "/admin/documents/preview") {
        previews += 1;
        return previewOf(String(body.doc_ids[0]), 1, previews === 1 ? 9 : 11);
      }
      if (/\/direct$/.test(p)) {
        directs += 1;
        bodies.push(body);
        if (directs === 1)
          throw notDone(
            409,
            answer("new-1", body, "removal_refused", {
              removal: {
                refused: "stale_confirmation",
                refused_detail: [],
                documents: [],
                by_outcome: {},
                earlier_file_steps: [],
              },
            }),
          );
        return answer("new-1", body, "done");
      }
      throw new Error(`unmocked path: ${p}`);
    });
    const changed = vi.fn();
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={changed} />);
    const item = await row("Synthetic spec v2");
    const dialog = await direct(item);
    await waitFor(() => expect(dialog.textContent).toMatch(/9 passages/));
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(await within(dialog).findByText(/counts you confirmed no longer hold/)).toBeTruthy();
    await waitFor(() => expect(dialog.textContent).toMatch(/11 passages/));
    expect(previews).toBe(2);
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(bodies[1].confirm_passages).toBe(11);
  });

  it("a preview without its two counts offers no removing direction and posts nothing (REVIEW-DEL7 m-4)", async () => {
    apiMock.mockImplementation(async (path: unknown) => {
      const p = String(path);
      if (p.includes("held=true")) return { documents: [HELD], total: 1, removal: ON };
      if (p === "/admin/documents/preview") {
        // a preview whose two values are missing (an older or broken server)
        const { documents } = previewOf("old-1");
        return { documents, removal: ON };
      }
      throw new Error(`unmocked path: ${p}`);
    });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic spec v2");
    const dialog = await direct(item);
    await waitFor(() => expect(previewCalls()).toHaveLength(1));
    expect(
      (
        within(dialog).getByRole("button", {
          name: "Replace the stored version",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(directCalls()).toHaveLength(0);
  });

  it("a 409 removal_disabled (the lever turned off meanwhile; detail alone) reads in plain words", async () => {
    route({
      direct: () => {
        throw new ApiError(409, "removal_disabled", { detail: "removal_disabled" });
      },
    });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic spec v2");
    const dialog = await direct(item);
    await waitFor(() => expect(dialog.textContent).toMatch(/9 passages/));
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    expect(await within(dialog).findByText(/Removal is switched off on this server/)).toBeTruthy();
    expect(dialog.textContent).not.toMatch(/removal_disabled/);
  });

  it("a stored version that came later: the confirmation warns that replacing goes back", async () => {
    route({ versions: [{ ...HELD, waiting: { ...HELD.waiting!, overtaken: true } }] });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const item = await row("Synthetic spec v2");
    expect(within(item).getByText("stored version is later")).toBeTruthy();
    const dialog = await direct(item);
    expect(dialog.textContent).toMatch(/goes back to an earlier version/);
  });

  it("nothing waits, or the server has no such route: no section at all", async () => {
    route({ versions: [] });
    const { container } = render(
      <WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />,
    );
    await waitFor(() => expect(apiMock).toHaveBeenCalled());
    expect(container.textContent).toBe("");
    cleanup();
    route({ versionsError: new ApiError(404, "Not Found") });
    const second = render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    await waitFor(() => expect(apiMock).toHaveBeenCalled());
    expect(second.container.textContent).toBe("");
  });

  it("reads the waiting versions again when the document list is read again", async () => {
    route();
    const { rerender } = render(
      <WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} refresh={0} />,
    );
    await row("Synthetic spec v2");
    const reads = () => apiMock.mock.calls.filter((c) => String(c[0]).includes("held=true")).length;
    const before = reads();
    rerender(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} refresh={1} />);
    await waitFor(() => expect(reads()).toBe(before + 1));
  });

  it("a table whose removal rule is not installed yet: NO direction is offered (DEL-6 refuses it then)", async () => {
    route({ versions: [HELD] });
    render(
      <WaitingVersions
        removal={{ ...ON, pending_rules: ["km.entities"] }}
        labelOf={labelOf}
        onChanged={() => {}}
      />,
    );
    const item = await row("Synthetic spec v2");
    for (const name of [/Replace/, /Keep beside/, /Discard/]) {
      expect((within(item).getByRole("radio", { name }) as HTMLInputElement).disabled).toBe(true);
    }
    expect(item.textContent).toMatch(/Removal cannot run on this server yet/);
    expect(directCalls()).toHaveLength(0);
  });

  it("each direction that was not done reads its outcome in plain words (DEL-6's 409 / 503 bodies)", async () => {
    const cases: [
      number,
      VersionDirectionResult["outcome"],
      RegExp,
      Partial<VersionDirectionResult>,
    ][] = [
      [409, "not_waiting", /no longer waits/, {}],
      [409, "not_possible", /cannot be directed that way/, {}],
      [503, "lock_timeout", /could not be locked in time/, {}],
      [
        409,
        "removal_refused",
        /removal was refused\. Nothing changed\. Not removed: one of its jobs is running/,
        {
          removal: {
            refused: null,
            refused_detail: [],
            documents: [
              {
                doc_id: "old-1",
                outcome: "busy",
                sha256: null,
                counts: {},
                parent: null,
                files: null,
                audit_id: null,
                reason: null,
              },
            ],
            by_outcome: { busy: 1 },
            earlier_file_steps: [],
          },
        },
      ],
    ];
    for (const [status, outcome, words, over] of cases) {
      route({
        versions: [HELD],
        direct: (id, body) => {
          throw notDone(status, answer(id, body, outcome, over));
        },
      });
      render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
      const item = await row("Synthetic spec v2");
      choose(item, /Keep beside/);
      const dialog = await direct(item);
      fireEvent.click(within(dialog).getByRole("button", { name: "Keep both" }));
      expect(await within(dialog).findByText(words)).toBeTruthy();
      expect(dialog.textContent).not.toMatch(/_/);
      cleanup();
      vi.clearAllMocks();
    }
  });

  it("more versions wait than one page lists: the screen says so", async () => {
    apiMock.mockImplementation(async (path: unknown) => {
      if (String(path).includes("held=true"))
        return { documents: [HELD], total: 501, offset: 0, limit: 500, removal: ON };
      throw new Error(`unmocked path: ${String(path)}`);
    });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    expect(await screen.findByRole("heading", { name: /Waiting versions \(501\)/ })).toBeTruthy();
    expect(screen.getByText(/The first 1 of 501 are listed/)).toBeTruthy();
  });
});

// OI-1260: a direction that removes a document sends the preview's id-set digest beside its two counts (the tests above
// are an older server's preview, with none, and their bodies are unchanged).
describe("OI-1260: a direction's digest", () => {
  it("REPLACE posts the counts and the digest of the stored version that goes", async () => {
    const DIGEST = "01".repeat(32);
    route();
    const base = apiMock.getMockImplementation();
    if (!base) throw new Error("no route");
    apiMock.mockImplementation(async (path: unknown, init?: unknown) => {
      const out = await base(path as string, init as RequestInit);
      return String(path) === "/admin/documents/preview"
        ? { ...(out as RemovalPreview), confirm_digest: DIGEST }
        : out;
    });
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={() => {}} />);
    const dialog = await direct(await row("Synthetic spec v2"));
    await waitFor(() => expect(dialog.textContent).toMatch(/1 document with 9 passages/));
    fireEvent.click(within(dialog).getByRole("button", { name: "Replace the stored version" }));
    await waitFor(() => expect(directCalls()).toHaveLength(1));
    expect(directCalls()[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({
        direction: "replace",
        seen_old: "old-1",
        confirm_documents: 1,
        confirm_passages: 9,
        confirm_digest: DIGEST,
      }),
    });
  });
});

// OI-1260 (REVIEW-OI1260-code m-1): a direction whose removal ran and refused the document because it changed after the
// preview (changed_since_confirmed: its unit read again under its locks held more, or its passages moved) reads the
// preview again, as a stale count does: the refused values leave the dialog, and the retry posts what goes NOW.
describe("OI-1260: a direction refused as changed since the confirmation", () => {
  it("reads the preview again and posts the NEW counts and digest", async () => {
    const FIRST = "0a".repeat(32);
    const SECOND = "0b".repeat(32);
    let previews = 0;
    let release: () => void = () => {};
    const held = new Promise<void>((r) => {
      release = r;
    });
    const bodies: Record<string, unknown>[] = [];
    apiMock.mockImplementation(async (path: unknown, init?: unknown) => {
      const p = String(path);
      const body = JSON.parse(String((init as { body?: string } | undefined)?.body ?? "{}"));
      if (p.includes("held=true")) return { documents: [HELD], total: 1, removal: ON };
      if (p === "/admin/documents/preview") {
        previews += 1;
        if (previews === 1) return { ...previewOf("old-1", 1, 9), confirm_digest: FIRST };
        await held; // the second reading is held until the test releases it
        return { ...previewOf("old-1", 2, 11), confirm_digest: SECOND };
      }
      if (/\/direct$/.test(p)) {
        bodies.push(body);
        if (bodies.length === 1)
          throw notDone(
            409,
            answer("new-1", body, "removal_refused", {
              removal: {
                refused: null,
                refused_detail: [],
                documents: [
                  {
                    doc_id: "old-1",
                    outcome: "changed_since_confirmed",
                    sha256: null,
                    counts: {},
                    parent: null,
                    files: null,
                    audit_id: null,
                    reason: null,
                  },
                ],
                by_outcome: { changed_since_confirmed: 1 },
                earlier_file_steps: [],
              },
            }),
          );
        return answer("new-1", body, "done");
      }
      throw new Error(`unmocked path: ${p}`);
    });
    const changed = vi.fn();
    render(<WaitingVersions removal={ON} labelOf={labelOf} onChanged={changed} />);
    const dialog = await direct(await row("Synthetic spec v2"));
    await waitFor(() => expect(dialog.textContent).toMatch(/1 document with 9 passages/));
    const button = () =>
      within(dialog).getByRole("button", {
        name: "Replace the stored version",
      }) as HTMLButtonElement;
    fireEvent.click(button());
    expect(await within(dialog).findByText(/changed after you confirmed/)).toBeTruthy();
    // the refused values leave the dialog while the preview is read again: nothing can be confirmed meanwhile
    await waitFor(() => expect(previews).toBe(2));
    expect(dialog.textContent).not.toMatch(/9 passages/);
    expect(button().disabled).toBe(true);
    release();
    await waitFor(() => expect(dialog.textContent).toMatch(/2 documents with 11 passages/));
    fireEvent.click(button());
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(bodies).toHaveLength(2);
    expect(bodies[0]).toMatchObject({
      confirm_documents: 1,
      confirm_passages: 9,
      confirm_digest: FIRST,
    });
    expect(bodies[1]).toMatchObject({
      confirm_documents: 2,
      confirm_passages: 11,
      confirm_digest: SECOND,
    });
  });
});
