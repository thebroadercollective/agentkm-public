// W11-DEL DEL-7: the admin's documents screen (DESIGN-W11DEL r1 A45.5; PLAN-W11DEL r0 DEL-7): the shared store's
// documents listed, several selected, ONE confirmation showing what goes (documents, passages, facts, pages touched,
// attachments), the per-document result; with [removal].enabled off the list is read-only and the remove control is
// hidden with a plain reason. The fixtures are DEL-6's route shapes (src/km/api/admin.py; DEL7-api-contract.txt).
// Synthetic titles, ids and counts only (no corpus text).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import { setRequestScope } from "../../api/scope";
import type {
  AdminDocument,
  AdminDocumentList,
  RemovalBatchResult,
  RemovalDocumentResult,
  RemovalFileStep,
  RemovalPreview,
} from "../../api/types";
import { StaticScopeProvider } from "../../components/scope/ScopeContext";
import { Documents } from "./Documents";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn() };
});
import { api } from "../../api/client";

const apiMock = vi.mocked(api);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  setRequestScope("corpus");
});

function doc(over: Partial<AdminDocument> & { doc_id: string }): AdminDocument {
  return {
    filename: null,
    title: null,
    status: "active",
    source_type: "pdf",
    language: "en",
    ingested_at: "2026-12-01T10:00:00+00:00",
    passages: 0,
    supersedes: null,
    version_kept_of: null,
    waiting: null,
    ...over,
  };
}

const DOCS: AdminDocument[] = [
  doc({ doc_id: "d-1", title: "Synthetic alpha", passages: 12 }),
  doc({ doc_id: "d-2", filename: "beta.eml", source_type: "email", passages: 3 }),
  doc({
    doc_id: "d-3",
    title: "Synthetic gamma",
    source_type: "docx",
    language: "fa",
    passages: 7,
    status: "intake",
    waiting: {
      old: "d-1",
      held: true,
      item_id: "i-1",
      overtaken: false,
      arrived: "2026-12-10T08:00:00+00:00",
    },
  }),
];

const ON = { enabled: true, max_batch: 25, pending_rules: [] as string[] };

function list(over: Partial<AdminDocumentList> = {}): AdminDocumentList {
  return {
    documents: DOCS,
    total: 3,
    limit: 50,
    offset: 0,
    removal: ON,
    ...over,
  };
}

const PREVIEW: RemovalPreview = {
  documents: [
    {
      doc_id: "d-1",
      exists: true,
      unit: ["d-1"],
      passages: 12,
      facts: 30,
      relations: 4,
      pages_touched: 2,
      entities_touched: 5,
      running_jobs: 0,
      queued_jobs: 1,
    },
    {
      doc_id: "d-2",
      exists: true,
      unit: ["c-9", "d-2"],
      passages: 10,
      facts: 8,
      relations: 1,
      pages_touched: 1,
      entities_touched: 2,
      running_jobs: 0,
      queued_jobs: 0,
    },
  ],
  confirm_documents: 3,
  confirm_passages: 22,
  removal: ON,
};

function files(state: RemovalFileStep["state"], error: string | null = null): RemovalFileStep {
  return {
    state,
    removed: { raw: 1 },
    error,
    problem_count: 0,
    resubmitted: state === "resubmitted",
    raw_missing: false,
    audit_id: 7,
  };
}

function res(
  doc_id: string,
  outcome: RemovalDocumentResult["outcome"],
  over: Partial<RemovalDocumentResult> = {},
): RemovalDocumentResult {
  return {
    doc_id,
    outcome,
    sha256: null,
    counts: {},
    parent: null,
    files: null,
    audit_id: null,
    reason: null,
    ...over,
  };
}

function batch(documents: RemovalDocumentResult[]): RemovalBatchResult {
  const by: RemovalBatchResult["by_outcome"] = {};
  for (const d of documents) by[d.outcome] = (by[d.outcome] ?? 0) + 1;
  return { documents, by_outcome: by, earlier_file_steps: [] };
}

const RESULT: RemovalBatchResult = batch([
  res("d-1", "removed", { files: files("done") }),
  res("c-9", "removed_with_parent", { parent: "d-2", files: files("done") }),
  res("d-2", "removed", { files: files("done") }),
]);

/** A whole-request refusal as DEL-6 answers it: 409 / 422 with detail = the token; nothing removed. */
function refused(token: string, extra: Record<string, unknown> = {}, status = 409): ApiError {
  return new ApiError(status, token, {
    detail: token,
    refused_detail: [],
    earlier_file_steps: [],
    ...extra,
  });
}

interface Opts {
  /** the rows GET /admin/documents?held=true answers (the waiting versions) */
  waiting?: AdminDocument[];
  list?: AdminDocumentList | (() => AdminDocumentList);
  listError?: unknown;
  preview?: () => RemovalPreview;
  remove?: (body: Record<string, unknown>) => unknown;
}

function route(opts: Opts = {}) {
  apiMock.mockImplementation(async (path: unknown, init?: unknown) => {
    const p = String(path);
    const body = JSON.parse(String((init as { body?: string } | undefined)?.body ?? "{}"));
    if (p.startsWith("/admin/documents?") && p.includes("held=true")) {
      if (opts.listError) throw opts.listError;
      const rows = opts.waiting ?? [];
      return list({ documents: rows, total: rows.length, limit: 500 });
    }
    if (p.startsWith("/admin/documents?")) {
      if (opts.listError) throw opts.listError;
      return typeof opts.list === "function" ? opts.list() : (opts.list ?? list());
    }
    if (p === "/admin/documents/preview") return opts.preview ? opts.preview() : PREVIEW;
    if (p === "/admin/documents/remove") return opts.remove ? opts.remove(body) : RESULT;
    throw new Error(`unmocked path: ${p}`);
  });
}

function calls(path: string) {
  return apiMock.mock.calls.filter((c) => String(c[0]) === path);
}

/** The document list's reads (the waiting versions' held=true read is the other section's). */
function listReads() {
  return apiMock.mock.calls.filter(
    (c) => String(c[0]).startsWith("/admin/documents?") && !String(c[0]).includes("held=true"),
  ).length;
}

async function shown() {
  return within(await screen.findByRole("table", { name: "Documents" }));
}

/** The confirmation values are shown (split across elements: read the whole line). */
async function previewed(dialog: HTMLElement, documents = 3) {
  const line = await within(dialog).findByTestId("removal-confirm-values");
  expect(line.textContent).toMatch(new RegExp(`This removes ${documents} documents`));
}

async function selectAndPreview(ids: string[]) {
  for (const id of ids) fireEvent.click(screen.getByRole("checkbox", { name: `select ${id}` }));
  fireEvent.click(screen.getByRole("button", { name: /Remove selected/ }));
  return screen.findByRole("dialog", { name: "Remove documents" });
}

describe("the documents screen (DEL-7)", () => {
  it("lists the shared store's documents with their title (or file name), type, language and passages", async () => {
    route();
    render(<Documents />);
    const t = await shown();
    expect(t.getByText("Synthetic alpha")).toBeTruthy();
    expect(t.getByText("beta.eml")).toBeTruthy();
    // DEL-6's D-2: a newer version is marked by its row's `waiting` (held), never by a top-level flag
    expect(t.getByText("newer version, held")).toBeTruthy();
    expect(t.getByText("intake")).toBeTruthy();
    expect(screen.getByText(/1–3 of 3/)).toBeTruthy();
  });

  it("searches and pages on the server", async () => {
    route({ list: list({ total: 120 }) });
    render(<Documents pageSize={50} />);
    await shown();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search documents" }), {
      target: { value: "alpha" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith("/admin/documents?limit=50&offset=0&q=alpha"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith("/admin/documents?limit=50&offset=50&q=alpha"),
    );
  });

  it("removal switched off: the list is read-only and the remove control is hidden with a plain reason", async () => {
    route({ list: list({ removal: { ...ON, enabled: false } }) });
    render(<Documents />);
    await shown();
    expect(screen.getByText(/Removal is switched off on this server/)).toBeTruthy();
    expect(screen.queryByText(/\[removal\]/)).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /Remove selected/ })).toBeNull();
  });

  it("a table whose removal rule is not installed yet: read-only, the tables named (DEL-6 refuses every act then)", async () => {
    route({ list: list({ removal: { ...ON, pending_rules: ["km.entities", "km.pages"] } }) });
    render(<Documents />);
    await shown();
    expect(
      screen.getByText(
        /no removal rule installed \(km\.entities, km\.pages\)\. The list is read-only/,
      ),
    ).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /Remove selected/ })).toBeNull();
  });

  it("a server that does not say whether removal is on is treated as off", async () => {
    const { removal: _drop, ...rest } = list();
    void _drop;
    route({ list: rest as AdminDocumentList });
    render(<Documents />);
    await shown();
    expect(screen.getByText(/does not say whether removal is switched on/)).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("a server without the documents route says so (no error wall)", async () => {
    route({ listError: new ApiError(404, "Not Found") });
    render(<Documents />);
    expect(await screen.findByText(/This server has no document list yet/)).toBeTruthy();
  });

  it("an admin-only route: a 403 says the admin role is required", async () => {
    route({ listError: new ApiError(403, "forbidden") });
    render(<Documents />);
    expect(await screen.findByText(/Admin role required/)).toBeTruthy();
  });

  it("scope mine: the shared store's documents are not listed (nothing is fetched)", async () => {
    route();
    render(
      <StaticScopeProvider scope="mine">
        <Documents />
      </StaticScopeProvider>,
    );
    expect(await screen.findByText(/managed in Team corpus/)).toBeTruthy();
    expect(apiMock).not.toHaveBeenCalled();
  });

  it("more than the batch cap selected: the remove control is disabled with the cap named", async () => {
    route({ list: list({ removal: { ...ON, max_batch: 2 } }) });
    render(<Documents />);
    await shown();
    for (const id of ["d-1", "d-2", "d-3"])
      fireEvent.click(screen.getByRole("checkbox", { name: `select ${id}` }));
    expect(screen.getByText(/At most 2 documents in one removal/)).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: /Remove selected/ }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("the preview shows what goes per document and in total, before anything is removed", async () => {
    route();
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    expect(calls("/admin/documents/preview")[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ doc_ids: ["d-1", "d-2"] }),
    });
    expect(dialog.textContent).toMatch(/22 passages/);
    expect(dialog.textContent).toMatch(/30 facts/);
    expect(dialog.textContent).toMatch(/2 pages/);
    expect(dialog.textContent).toMatch(/with 1 attachment/);
    expect(dialog.textContent).toMatch(/1 queued job goes with it/);
    expect(dialog.textContent).toMatch(/source removed/);
    expect(calls("/admin/documents/remove")).toHaveLength(0);
  });

  it("one confirmation: the admin types the document count, then ONE request removes them all with the counts seen", async () => {
    route();
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    const confirm = within(dialog).getByRole("button", {
      name: "Remove 3 documents",
    }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "2" },
    });
    expect(confirm.disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);
    await waitFor(() => expect(calls("/admin/documents/remove")).toHaveLength(1));
    expect(calls("/admin/documents/remove")[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({ doc_ids: ["d-1", "d-2"], confirm_documents: 3, confirm_passages: 22 }),
    });
    const results = await within(dialog).findByRole("table", { name: "Removal results" });
    expect(results.textContent).toMatch(/Synthetic alpha.*Removed/);
    expect(results.textContent).toMatch(/Removed with the document it is attached to/);
    expect(dialog.textContent).toMatch(/3 of 3 documents removed/);
  });

  it("a second identical request finds nothing: each document reads Already gone", async () => {
    route({ remove: () => batch([res("d-1", "not_found"), res("d-2", "not_found")]) });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    const results = await within(dialog).findByRole("table", { name: "Removal results" });
    expect(within(results).getAllByText(/Already gone/)).toHaveLength(2);
    expect(dialog.textContent).toMatch(/0 of 2 documents removed/);
  });

  it("a partial failure is reported per document inside the one result", async () => {
    route({ remove: () => batch([res("d-1", "removed"), res("d-2", "busy")]) });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    const results = await within(dialog).findByRole("table", { name: "Removal results" });
    expect(results.textContent).toMatch(/one of its jobs is running/);
    expect(dialog.textContent).toMatch(/1 of 2 documents removed/);
    // closing keeps the one that was not removed selected, for a retry
    fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    expect((screen.getByRole("checkbox", { name: "select d-2" }) as HTMLInputElement).checked).toBe(
      true,
    );
    expect((screen.getByRole("checkbox", { name: "select d-1" }) as HTMLInputElement).checked).toBe(
      false,
    );
  });

  it("a whole-request refusal (removal switched off meanwhile) reads in plain words and nothing changes", async () => {
    route({
      remove: () => {
        throw refused("removal_disabled");
      },
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    expect(await within(dialog).findByText(/Removal is switched off on this server/)).toBeTruthy();
    expect(dialog.textContent).not.toMatch(/removal_disabled/);
    expect(within(dialog).queryByRole("table", { name: "Removal results" })).toBeNull();
  });

  it("stale counts: the preview is read again and the admin confirms the NEW counts", async () => {
    let previews = 0;
    let removes = 0;
    route({
      preview: () => {
        previews += 1;
        return previews === 1 ? PREVIEW : { ...PREVIEW, confirm_passages: 25 };
      },
      remove: (body) => {
        removes += 1;
        if (removes === 1)
          throw refused("stale_confirmation", { confirm_documents: 3, confirm_passages: 25 });
        expect(body.confirm_passages).toBe(25);
        return RESULT;
      },
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    const typed = within(dialog).getByLabelText(/Type the number of documents/);
    fireEvent.change(typed, { target: { value: "3" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    expect(await within(dialog).findByText(/counts you confirmed no longer hold/)).toBeTruthy();
    await waitFor(() =>
      expect(within(dialog).getByTestId("removal-confirm-values").textContent).toMatch(
        /25 passages/,
      ),
    );
    // the field is drawn again with the new preview (REVIEW-DEL7 m-3: the old one left the screen meanwhile)
    const retyped = within(dialog).getByLabelText(/Type the number of documents/);
    expect((retyped as HTMLInputElement).value).toBe("");
    fireEvent.change(retyped, { target: { value: "3" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    await within(dialog).findByRole("table", { name: "Removal results" });
    expect(removes).toBe(2);
  });

  it("stale counts: while the preview is read again, the refused counts cannot be confirmed (REVIEW-DEL7 m-3)", async () => {
    let previews = 0;
    let release: (p: RemovalPreview) => void = () => {};
    route({
      preview: () => {
        previews += 1;
        if (previews === 1) return PREVIEW;
        return new Promise<RemovalPreview>((r) => {
          release = r;
        }) as unknown as RemovalPreview;
      },
      remove: () => {
        throw refused("stale_confirmation", { confirm_documents: 3, confirm_passages: 25 });
      },
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    expect(await within(dialog).findByText(/counts you confirmed no longer hold/)).toBeTruthy();
    await waitFor(() => expect(previews).toBe(2));
    expect(within(dialog).queryByTestId("removal-confirm-values")).toBeNull();
    expect(within(dialog).queryByRole("button", { name: /^Remove \d/ })).toBeNull();
    expect(calls("/admin/documents/remove")).toHaveLength(1);
    await act(async () => release({ ...PREVIEW, confirm_passages: 25 }));
    expect(within(dialog).getByTestId("removal-confirm-values").textContent).toMatch(/25 passages/);
  });

  it("a running job is named in the preview: that document will not be removed", async () => {
    route({
      preview: () => ({
        ...PREVIEW,
        documents: [{ ...PREVIEW.documents[0], running_jobs: 1, queued_jobs: 0 }],
        confirm_documents: 1,
        confirm_passages: 12,
      }),
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1"]);
    expect(await within(dialog).findByText(/A job of this document is running/)).toBeTruthy();
  });

  it("every selected document already gone: nothing to remove, no confirmation offered", async () => {
    route({
      preview: () => ({
        ...PREVIEW,
        documents: [{ ...PREVIEW.documents[0], exists: false, unit: [] }],
        confirm_documents: 0,
        confirm_passages: 0,
      }),
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1"]);
    expect(await within(dialog).findByText(/Nothing to remove/)).toBeTruthy();
    expect(within(dialog).queryByRole("button", { name: /^Remove \d/ })).toBeNull();
  });

  it("the versions that wait for a direction are shown above the list (WaitingVersions.test.tsx)", async () => {
    route({ waiting: [DOCS[2]] });
    render(<Documents />);
    expect(await screen.findByRole("heading", { name: /Waiting versions \(1\)/ })).toBeTruthy();
    // DEL-6's D-1: the list read with held=true, never a /versions route
    expect(apiMock).toHaveBeenCalledWith("/admin/documents?limit=500&offset=0&held=true");
    expect(calls("/admin/documents/versions")).toHaveLength(0);
    const waiting = screen.getByRole("list", { name: "Waiting versions" });
    expect(waiting.textContent).toMatch(/Synthetic gamma/);
    // the stored version is named by the label the document list showed for it
    await waitFor(() => expect(waiting.textContent).toMatch(/newer version of Synthetic alpha/));
  });

  it("a failed request: the dialog says so, and closing it reads the list again (some may have gone)", async () => {
    route({
      remove: () => {
        throw new ApiError(500, "boom");
      },
    });
    render(<Documents />);
    await shown();
    const before = listReads();
    const dialog = await selectAndPreview(["d-1"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    expect(await within(dialog).findByText(/Could not remove: boom/)).toBeTruthy();
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(listReads()).toBeGreaterThan(before));
  });

  it("paging numbers the server leaves out read as this page's own", async () => {
    const { total: _t, offset: _o, ...rest } = list();
    void _t;
    void _o;
    route({ list: rest as AdminDocumentList });
    render(<Documents />);
    await shown();
    expect(screen.getByText(/1–3 of 3/)).toBeTruthy();
  });

  it("after the result is closed the list is read again", async () => {
    route();
    render(<Documents />);
    await shown();
    const before = listReads();
    const dialog = await selectAndPreview(["d-1"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    await within(dialog).findByRole("table", { name: "Removal results" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    await waitFor(() => expect(listReads()).toBeGreaterThan(before));
  });

  it("each removed document's file step is worded by its state (REVIEW-DEL7 m-8)", async () => {
    route({
      list: list({
        documents: ["f-1", "f-2", "f-3", "f-4", "f-5"].map((id) =>
          doc({ doc_id: id, title: `Synthetic ${id}` }),
        ),
        total: 5,
      }),
      preview: () => ({ ...PREVIEW, confirm_documents: 5, confirm_passages: 5 }),
      remove: () =>
        batch([
          res("f-1", "removed", { files: files("done") }),
          res("f-2", "removed", { files: files("pending", "OSError") }),
          res("f-3", "removed", { files: files("refused", "OtherRoots") }),
          res("f-4", "removed", { files: files("abandoned", "abandoned") }),
          res("f-5", "removed", { files: files("resubmitted") }),
        ]),
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["f-1", "f-2", "f-3", "f-4", "f-5"]);
    await previewed(dialog, 5);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "5" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 5 documents" }));
    const results = await within(dialog).findByRole("table", { name: "Removal results" });
    const row = (id: string) =>
      within(results).getByText(`Synthetic ${id}`).closest("tr")!.textContent ?? "";
    expect(row("f-1")).not.toMatch(/files/);
    expect(row("f-2")).toMatch(/not removed yet; the server finishes that later/);
    expect(row("f-3")).toMatch(/its files were not removed: the server may not remove files here/);
    expect(row("f-3")).not.toMatch(/finishes that later/);
    expect(row("f-4")).toMatch(/abandoned by an operator/);
    expect(row("f-4")).not.toMatch(/finishes that later/);
    expect(row("f-5")).not.toMatch(/files/);
    expect(results.textContent).not.toMatch(/OSError|OtherRoots|_/);
  });

  it("earlier file steps run again are not called finished when one still waits (REVIEW-DEL7-wire n-1)", async () => {
    const earlier = (id: string, state: string) => ({
      remove_audit_id: 1,
      doc_id: id,
      sha256: "0".repeat(64),
      files: files(state as RemovalFileStep["state"], state === "done" ? null : "OSError"),
    });
    route({
      remove: () => ({
        ...RESULT,
        earlier_file_steps: [earlier("e-1", "done"), earlier("e-2", "pending")],
      }),
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog, 3);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    await within(dialog).findByRole("table", { name: "Removal results" });
    expect(dialog.textContent).toMatch(/2 earlier removals again; 1 of them still wait/);
    expect(dialog.textContent).not.toMatch(/finished the file clean-up/);
  });

  it("a pending-rules refusal names the tables the server listed (its refused_detail)", async () => {
    route({
      remove: () => {
        throw refused("pending_rules", { refused_detail: ["km.entities"] });
      },
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    expect(
      await within(dialog).findByText(
        /no removal rule installed \(km\.entities\)\. Nothing was removed/,
      ),
    ).toBeTruthy();
  });
});

// OI-1260: the removal sends the preview's id-set digest back beside the two counts (the tests above are an older
// server's preview, with none, and their bodies are unchanged); a document whose unit changed under its locks comes back
// changed_since_confirmed, worded plainly, counted as not removed and kept selected for a retry.
describe("OI-1260: the removal's digest and the changed_since_confirmed outcome", () => {
  const DIGEST = "ef".repeat(32);

  it("one request removes them with the counts and the digest seen", async () => {
    route({ preview: () => ({ ...PREVIEW, confirm_digest: DIGEST }) });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    await waitFor(() => expect(calls("/admin/documents/remove")).toHaveLength(1));
    expect(calls("/admin/documents/remove")[0][1]).toEqual({
      method: "POST",
      body: JSON.stringify({
        doc_ids: ["d-1", "d-2"],
        confirm_documents: 3,
        confirm_passages: 22,
        confirm_digest: DIGEST,
      }),
    });
  });

  it("a document changed under its lock reads in plain words, is not counted removed and stays selected", async () => {
    route({
      preview: () => ({ ...PREVIEW, confirm_digest: DIGEST }),
      remove: () =>
        batch([
          res("d-1", "changed_since_confirmed"),
          res("c-9", "removed_with_parent", { parent: "d-2", files: files("done") }),
          res("d-2", "removed", { files: files("done") }),
        ]),
    });
    render(<Documents />);
    await shown();
    const dialog = await selectAndPreview(["d-1", "d-2"]);
    await previewed(dialog);
    fireEvent.change(within(dialog).getByLabelText(/Type the number of documents/), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove 3 documents" }));
    const results = await within(dialog).findByRole("table", { name: "Removal results" });
    expect(results.textContent).toMatch(/Not removed: it changed after you confirmed/);
    expect(results.textContent).not.toMatch(/changed_since_confirmed/);
    expect(dialog.textContent).toMatch(/2 of 3 documents removed/);
    fireEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    expect((screen.getByRole("checkbox", { name: "select d-1" }) as HTMLInputElement).checked).toBe(
      true,
    );
    expect((screen.getByRole("checkbox", { name: "select d-2" }) as HTMLInputElement).checked).toBe(
      false,
    );
  });
});
