// My documents (session 142 lane E-UI): PUS-T5.2 (the size total and its block, chips, usage, folders with Re-sync,
// Delete with the retention line read from the API), the status lines (PUS-P5-X2's retrieval-set line, figures,
// switched off), PUS-P5-X3 (the privacy-limit help) and PUS-P5-X5 (a synthetic Persian name in a right-to-left
// document keeps its row). The network is mocked at the api/store boundary.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../api/client";
import { DETAIL_SWITCHED_OFF } from "../api/scope";
import { MiB, PERSIAN_NAME, storeDoc, storeView } from "../api/storeFixtures";
import type { MyStore } from "../api/store";

vi.mock("../api/store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/store")>();
  return {
    ...actual,
    getMyStore: vi.fn(),
    getMyDocument: vi.fn(),
    deleteMyDocument: vi.fn(),
    openUploadSession: vi.fn(),
    uploadSessionFiles: vi.fn(),
    commitUploadSession: vi.fn(),
    discardUploadSession: vi.fn(),
    resyncFolder: vi.fn(),
  };
});
import * as storeApi from "../api/store";

import { STRINGS } from "./my-documents/strings";
import { MyDocuments } from "./MyDocuments";

const api = vi.mocked(storeApi);

function sized(name: string, bytes: number, rel = ""): File {
  const f = new File(["x"], name);
  Object.defineProperty(f, "size", { value: bytes });
  if (rel) Object.defineProperty(f, "webkitRelativePath", { value: rel });
  return f;
}

let current: MyStore;

beforeEach(() => {
  current = storeView({
    used_bytes: 90 * MiB,
    remaining_bytes: 10 * MiB,
    documents_total: 2,
    documents: [
      storeDoc({ doc_id: "d-1", filename: "synthetic-a.pdf", status: "searchable" }),
      storeDoc({ doc_id: "d-2", filename: "scan.pdf", status: "waiting_for_ocr", bytes: 5 * MiB }),
    ],
  });
  api.getMyStore.mockImplementation(async () => current);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  document.documentElement.removeAttribute("dir");
});

function mount() {
  return render(
    <MemoryRouter>
      <MyDocuments />
    </MemoryRouter>,
  );
}

async function pickFiles(...files: File[]) {
  const input = screen.getByTestId("pick-files") as HTMLInputElement;
  await act(async () => {
    fireEvent.change(input, { target: { files } });
  });
}

describe("usage, chips and status lines", () => {
  it("shows usage against the quota and a chip per document", async () => {
    mount();
    expect((await screen.findByTestId("usage")).textContent).toMatch(
      /90 MB of 100 MB used.*10 MB left.*2 documents/,
    );
    const rows = screen.getAllByRole("row");
    expect(within(rows[1]).getByText("Searchable")).toBeTruthy();
    expect(within(rows[2]).getByText("Waiting for OCR")).toBeTruthy();
  });

  it("in the retrieval set, says deeper features arrive with the ingestion set; not in the ingestion set", async () => {
    mount();
    expect(await screen.findByText(STRINGS.retrievalSetLine)).toBeTruthy();
    cleanup();
    current = { ...current, phase: "ingestion" };
    mount();
    await screen.findByTestId("usage");
    expect(screen.queryByText(STRINGS.retrievalSetLine)).toBeNull();
  });

  it("says when the indexes are being set up and when pages are being regenerated", async () => {
    current = { ...current, indexes_ready: false, pages_pending: 3 };
    mount();
    expect(await screen.findByText(STRINGS.indexesPending)).toBeTruthy();
    expect(screen.getByText(/3 pages are being regenerated/)).toBeTruthy();
    expect(screen.getByText(STRINGS.retrievalSetLine)).toBeTruthy();
  });

  it("a frozen store: the switched-off message, the list, and no way to upload", async () => {
    current = { ...current, enabled: false, frozen: true };
    mount();
    expect(await screen.findByText(/Your personal store is switched off/)).toBeTruthy();
    expect(screen.getByText("synthetic-a.pdf")).toBeTruthy();
    expect(screen.queryByTestId("drop-zone")).toBeNull();
  });

  it("no store: says so (never a generic error)", async () => {
    current = storeView({ enabled: false, frozen: false });
    mount();
    expect(await screen.findByText(STRINGS.notEnabled)).toBeTruthy();
  });

  it("a store whose purge is requested (the fixed 403) reads the switched-off text", async () => {
    api.getMyStore.mockRejectedValue(new ApiError(403, DETAIL_SWITCHED_OFF));
    mount();
    expect(await screen.findByText(/Your personal store is switched off/)).toBeTruthy();
    expect(screen.queryByText(/403/)).toBeNull();
  });

  it("states the privacy limit (PUS-P5-X3, string key privacyLimit)", async () => {
    mount();
    await screen.findByTestId("usage");
    const help = document.querySelector('[data-string-key="privacyLimit"]');
    expect(help?.textContent).toContain(STRINGS.privacyLimit);
    expect(STRINGS.privacyLimit).toMatch(/shell or database access/);
  });
});

describe("the size total before upload (R-141b-21)", () => {
  it("over the remaining space: blocked with 'over by N MB', and nothing is sent", async () => {
    mount();
    await screen.findByTestId("usage");
    await pickFiles(sized("a.pdf", 6 * MiB), sized("b.pdf", 6 * MiB));
    const sel = screen.getByTestId("selection");
    expect(sel.textContent).toMatch(/2 files, 12 MB in total · 10 MB left/);
    expect(within(sel).getByText(/over by 2\.0 MB/)).toBeTruthy();
    const up = within(sel).getByRole("button", { name: "Upload 2 files" }) as HTMLButtonElement;
    expect(up.disabled).toBe(true);
    fireEvent.click(up);
    expect(api.openUploadSession).not.toHaveBeenCalled();
  });

  it("exactly at the remaining space: allowed; the flow opens, sends and commits", async () => {
    api.openUploadSession.mockResolvedValue({
      session_id: "s-1",
      expires_at: "2026-11-13T00:00:00Z",
      reserved_bytes: 10 * MiB,
      slack_bytes: 0,
      files: [{ relpath: "a.pdf", file_seq: 0 }],
      skipped: [],
    });
    api.uploadSessionFiles.mockResolvedValue({
      received: [{ file_seq: 0, bytes: 10 * MiB }],
      received_bytes: 10 * MiB,
    });
    api.commitUploadSession.mockResolvedValue({
      session_id: "s-1",
      files: [{ file_seq: 0, relpath: "a.pdf", outcome: "accepted", doc_id: "d-9" }],
      used_bytes: 100 * MiB,
      remaining_bytes: 0,
    });
    mount();
    await screen.findByTestId("usage");
    await pickFiles(sized("a.pdf", 10 * MiB));
    const up = screen.getByRole("button", { name: "Upload 1 file" }) as HTMLButtonElement;
    expect(up.disabled).toBe(false);
    await act(async () => {
      fireEvent.click(up);
    });
    await waitFor(() => expect(api.commitUploadSession).toHaveBeenCalledWith("s-1"));
    expect(api.openUploadSession).toHaveBeenCalledWith(
      [{ relpath: "a.pdf", size: 10 * MiB }],
      null,
    );
    expect(await screen.findByText(/Upload finished: 1 added\./)).toBeTruthy();
  });

  it("the server's own over_quota refusal (a race) is shown with its numbers", async () => {
    api.openUploadSession.mockRejectedValue(
      new storeApi.UploadRefused({
        detail: "over_quota",
        selection_bytes: 9 * MiB,
        remaining_bytes: 8 * MiB,
        over_by_bytes: 1 * MiB,
      }),
    );
    mount();
    await screen.findByTestId("usage");
    await pickFiles(sized("a.pdf", 9 * MiB));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Upload 1 file" }));
    });
    expect(await screen.findByText(/Not uploaded: the selection is over by 1\.0 MB/)).toBeTruthy();
    expect(api.uploadSessionFiles).not.toHaveBeenCalled();
  });

  it("a file over the per-file cap is a named warning, not a block; the server's own refusal names it (review MINOR-1)", async () => {
    current = { ...current, upload_limit_bytes: 2 * MiB };
    api.openUploadSession.mockRejectedValue(
      new storeApi.UploadRefused({ detail: "file_too_large", limit_bytes: 2 * MiB }),
    );
    mount();
    await screen.findByTestId("usage");
    await pickFiles(sized("notes.pdf", 1 * MiB), sized("holiday.mp4", 3 * MiB));
    const sel = screen.getByTestId("selection");
    expect(
      within(sel).getByText(/Larger than the 2\.0 MB limit per file: holiday\.mp4/),
    ).toBeTruthy();
    const up = within(sel).getByRole("button", { name: "Upload 2 files" }) as HTMLButtonElement;
    expect(up.disabled).toBe(false);
    await act(async () => {
      fireEvent.click(up);
    });
    expect(api.openUploadSession).toHaveBeenCalled();
    expect(
      await screen.findByText(/Not uploaded: larger than the 2\.0 MB limit per file: holiday\.mp4/),
    ).toBeTruthy();
    expect(api.uploadSessionFiles).not.toHaveBeenCalled();
  });

  it("a folder pick uploads into a folder named after it", async () => {
    mount();
    await screen.findByTestId("usage");
    const input = screen.getByTestId("pick-folder") as HTMLInputElement;
    expect(input.hasAttribute("webkitdirectory")).toBe(true);
    await act(async () => {
      fireEvent.change(input, { target: { files: [sized("a.md", 10, "Notes/a.md")] } });
    });
    expect(screen.getByTestId("selection").textContent).toMatch(/Folder Notes: 1 file/);
  });
});

describe("folders and re-sync (R-141b-6)", () => {
  it("re-sync compares by sha256 and offers only the new and changed files; nothing is deleted", async () => {
    current = {
      ...current,
      folders: [{ folder_id: "f-1", name: "Notes", file_count: 2, last_synced_at: null }],
    };
    api.resyncFolder.mockResolvedValue({ new: ["c.md"], changed: ["a.md"], unchanged: 1 });
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Re-sync" }));
    const input = screen.getByTestId("pick-resync") as HTMLInputElement;
    await act(async () => {
      fireEvent.change(input, {
        target: {
          files: [
            new File(["one"], "a.md", {}),
            new File(["two"], "b.md", {}),
            new File(["three"], "c.md", {}),
          ].map((f) => {
            Object.defineProperty(f, "webkitRelativePath", { value: `Notes/${f.name}` });
            return f;
          }),
        },
      });
    });
    await waitFor(() => expect(api.resyncFolder).toHaveBeenCalled());
    const [folderId, listed] = api.resyncFolder.mock.calls[0];
    expect(folderId).toBe("f-1");
    expect(listed.map((f) => f.relpath)).toEqual(["a.md", "b.md", "c.md"]);
    expect(listed.every((f) => /^[0-9a-f]{64}$/.test(f.sha256))).toBe(true);
    expect(await screen.findByRole("button", { name: "Upload 1 new and 1 changed" })).toBeTruthy();
    expect(screen.getByText(/Files no longer in the folder stay in your store/)).toBeTruthy();
    expect(api.deleteMyDocument).not.toHaveBeenCalled();
  });
});

describe("re-sync of the wrong folder (review NIT-4)", () => {
  it("a picked folder whose name is not the target's is refused before anything is hashed or sent", async () => {
    current = {
      ...current,
      folders: [{ folder_id: "f-1", name: "Notes", file_count: 2, last_synced_at: null }],
    };
    mount();
    fireEvent.click(await screen.findByRole("button", { name: "Re-sync" }));
    const input = screen.getByTestId("pick-resync") as HTMLInputElement;
    await act(async () => {
      fireEvent.change(input, {
        target: { files: [sized("a.md", 10, "Holiday/a.md")] },
      });
    });
    expect(
      await screen.findByText(/This is the folder .*Holiday.*, not .*Notes.*\. Pick .*Notes/),
    ).toBeTruthy();
    expect(api.resyncFolder).not.toHaveBeenCalled();
  });
});

describe("delete", () => {
  it("names the backup retention read from the API, then deletes", async () => {
    current = { ...current, retention_days: 21 };
    api.deleteMyDocument.mockResolvedValue({ deleted: true, doc_id: "d-1", freed_bytes: 2 * MiB });
    mount();
    await screen.findByTestId("usage");
    fireEvent.click(screen.getAllByRole("button", { name: "Delete" })[0]);
    expect(screen.getByTestId("retention-line").textContent).toBe(
      "Removed from AgentKM now. Backup copies expire after 21 days.",
    );
    const dialog = screen.getByRole("dialog");
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    });
    expect(api.deleteMyDocument).toHaveBeenCalledWith("d-1");
    expect(await screen.findByText(/Deleted\. 2\.0 MB freed\./)).toBeTruthy();
  });

  it("with no readable retention (0) there is no retention line rather than a wrong one", async () => {
    current = { ...current, retention_days: 0 };
    mount();
    await screen.findByTestId("usage");
    fireEvent.click(screen.getAllByRole("button", { name: "Delete" })[0]);
    expect(screen.queryByTestId("retention-line")).toBeNull();
  });
});

describe("the document detail", () => {
  it("a queued document whose figures are re-indexed reads 'Searchable · re-indexing figures'", async () => {
    api.getMyDocument.mockResolvedValue({
      ...storeDoc({ doc_id: "d-1", status: "queued" }),
      page_count: 4,
      language: "fa",
      source_type: "techdoc",
      figure_deferred: true,
      stages: [{ stage: "figure", status: "queued", reason_code: null }],
    });
    mount();
    await screen.findByTestId("usage");
    await act(async () => {
      fireEvent.click(screen.getAllByRole("button", { name: "Details" })[0]);
    });
    expect((await screen.findByTestId("document-detail")).textContent).toMatch(
      /Searchable · re-indexing figures/,
    );
  });
});

describe("right to left (PUS-P5-X5)", () => {
  it("a synthetic Persian name with Persian digits keeps its own direction and its row's columns", async () => {
    document.documentElement.setAttribute("dir", "rtl");
    current = {
      ...current,
      documents: [storeDoc({ doc_id: "d-fa", filename: PERSIAN_NAME, status: "figures_pending" })],
      documents_total: 1,
    };
    mount();
    const name = await screen.findByText(PERSIAN_NAME);
    expect(name.tagName).toBe("BDI");
    expect(name.getAttribute("dir")).toBe("auto");
    const row = name.closest("tr") as HTMLElement;
    const cells = within(row).getAllByRole("cell");
    expect(cells).toHaveLength(5);
    expect(cells[1].textContent).toBe("2.0 MB");
    expect(cells[2].textContent).toBe("Searchable · figures pending");
    // Interface text stays English; the numbers the screen writes are Latin digits.
    expect(screen.getByTestId("usage").textContent).toMatch(/^[\x20-\x7e·…—]*$/);
  });
});
