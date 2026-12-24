// Owner R-147-197: every screen that names a document by its file name shows its stored title when the server sends
// one, with the file name still visible. The other direction (no title: exactly today's output) is each screen's own
// suite, which this lane leaves unedited, plus the DocName cases here. Synthetic names only.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { storeDoc, storeView } from "../api/storeFixtures";
import type { AdminDocument, ChunkView, Citation, PageSource, Tension } from "../api/types";
import { citeName, citeTitle, CitationRail } from "./CitationRail";
import { WIRE_CHUNK_CITE, WIRE_CLAIM_ROW_CITE } from "./citationFixtures";
import { CitedPicture } from "./CitedPicture";
import { DocName, docFileLabel, docNameText } from "./DocName";
import { ProbeForm } from "./ProbeForm";
import { QuarantineTable } from "./QuarantineTable";
import { ReviewPreview } from "./ReviewPreview";
import type { QueueItem } from "./ReviewQueue";
import { SourcePassageModal } from "./SourcePassageModal";
import { SourcesDrawer } from "./SourcesDrawer";
import { TensionTable } from "./TensionTable";
import { deliveredFromCitations } from "./inspector/traceModel";
import { Documents } from "../views/admin/Documents";
import { WaitingVersions } from "../views/admin/WaitingVersions";
import { MyDocuments } from "../views/MyDocuments";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return { ...actual, chunkView: vi.fn(), api: vi.fn(), searchDocuments: vi.fn() };
});
vi.mock("../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/endpoints")>();
  return { ...actual, getPageSources: vi.fn() };
});
vi.mock("../api/store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/store")>();
  return { ...actual, getMyStore: vi.fn() };
});
import { api, ApiError, chunkView, searchDocuments } from "../api/client";
import { getPageSources } from "../api/endpoints";
import { getMyStore } from "../api/store";

const FILE = "synthetic-procedure-07.pdf";
const TITLE = "رویه بازرسی ساختگی";

const view = (over: Partial<ChunkView> = {}): ChunkView => ({
  text: "synthetic passage",
  char_start: 0,
  char_end: 9,
  doc_id: "d-1",
  doc_title: FILE,
  page: null,
  language: "en",
  visual: false,
  page_image_url: null,
  ...over,
});

beforeEach(() => {
  vi.mocked(chunkView).mockResolvedValue(view({ display_title: TITLE }));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const wrap = (ui: ReactElement) => render(<MemoryRouter>{ui}</MemoryRouter>);

/** The title is shown in its own direction with its whole text in the tooltip, and the file name beside it. */
function expectBoth(root: HTMLElement) {
  const t = within(root).getByText(TITLE);
  expect(t.getAttribute("dir")).toBe("auto");
  expect(within(root).getAllByText(FILE, { exact: false }).length).toBeGreaterThan(0);
  return t;
}

describe("DocName", () => {
  it.each([undefined, null, ""])("without a title (%s) is the bare file name, no element", (t) => {
    const { container } = render(<DocName name={FILE} title={t} />);
    expect(container.innerHTML).toBe(FILE);
    expect(docNameText(FILE, t)).toBe(FILE);
  });

  it.each([true, false])("isolates each name in its own direction (inline %s)", (inline) => {
    const { container } = render(<DocName name={FILE} title={TITLE} inline={inline} />);
    const parts = [...container.querySelectorAll("bdi")];
    expect(parts.map((b) => [b.textContent, b.getAttribute("dir"), b.title])).toEqual([
      [TITLE, "auto", TITLE],
      [FILE, "auto", FILE],
    ]);
  });

  it("is plain text: markup in a title is never interpreted", () => {
    const { container } = render(<DocName name={FILE} title="<b>x</b> **y** [1]" />);
    expect(container.querySelector("b")).toBeNull();
    expect(container.textContent).toContain("<b>x</b> **y** [1]");
  });

  it("isolates both names inside a plain string", () => {
    expect(docNameText(FILE, TITLE)).toBe(`⁨${TITLE}⁩ (⁨${FILE}⁩)`);
  });
});

describe("answer sources", () => {
  it("the rail shows the title with the file name under it, before the passage has loaded too", async () => {
    vi.mocked(chunkView).mockReturnValue(new Promise(() => {}));
    wrap(
      <CitationRail
        citations={[{ ...WIRE_CHUNK_CITE, title: FILE, display_title: TITLE }]}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    expect(expectBoth(screen.getByRole("list")).title).toBe(TITLE);
  });

  it("the rail takes the title of the passage view, and opens the passage under it", async () => {
    wrap(
      <CitationRail
        citations={[{ ...WIRE_CHUNK_CITE, title: FILE }]}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    await screen.findByText(TITLE);
    fireEvent.click(screen.getByRole("button", { name: "Open passage" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("heading").textContent).toBe(`[2] ${TITLE} (${FILE})`);
    expectBoth(dialog);
  });

  it("a source that left the store shows no title, only the name it was cited with", async () => {
    vi.mocked(chunkView).mockRejectedValue(new ApiError(404, "gone", { source_state: "removed" }));
    wrap(
      <CitationRail
        citations={[{ ...WIRE_CHUNK_CITE, title: FILE, display_title: TITLE }]}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    await screen.findByTestId("source-gone");
    expect(screen.queryByText(TITLE)).toBeNull();
    expect(screen.getByText(FILE)).toBeTruthy();
  });

  it.each([
    ["off", TITLE, TITLE, undefined],
    ["off, a title only the view had", undefined, TITLE, undefined],
    ["on", undefined, undefined, TITLE],
  ])("a loaded passage view gives way to a newer delivery: %s", async (_n, first, seen, next) => {
    const c = (t?: string): Citation => ({
      ...WIRE_CHUNK_CITE,
      title: FILE,
      ...(t ? { display_title: t } : {}),
    });
    const rail = (cite: Citation) => (
      <MemoryRouter>
        <CitationRail citations={[cite]} activeCiteId={null} onSelect={() => {}} />
      </MemoryRouter>
    );
    vi.mocked(chunkView).mockResolvedValue(view(seen ? { display_title: seen } : {}));
    const { rerender } = render(rail(c(first)));
    await screen.findByText(/synthetic/, { selector: "p, mark" });
    expect(screen.queryAllByText(TITLE)).toHaveLength(seen ? 1 : 0);
    rerender(rail(c(next)));
    expect(screen.queryAllByText(TITLE)).toHaveLength(next ? 1 : 0);
    expect(screen.getByText(FILE)).toBeTruthy();
    expect(chunkView).toHaveBeenCalledTimes(1);
  });

  it("a view read after the delivery decides: none there, none shown", async () => {
    vi.mocked(chunkView).mockResolvedValue(view());
    wrap(
      <CitationRail
        citations={[{ ...WIRE_CHUNK_CITE, title: FILE, display_title: TITLE }]}
        activeCiteId={null}
        onSelect={() => {}}
      />,
    );
    await screen.findByText(/synthetic/, { selector: "p, mark" });
    expect(screen.queryByText(TITLE)).toBeNull();
  });

  it("a mark's accessible name leads with the title; the name the copied text uses never changes", () => {
    const c: Citation = { ...WIRE_CLAIM_ROW_CITE, display_title: TITLE };
    expect(citeTitle(c)).toBe(citeTitle(WIRE_CLAIM_ROW_CITE));
    expect(citeName(c)).toContain(TITLE);
    expect(citeName(WIRE_CLAIM_ROW_CITE)).toBe(citeTitle(WIRE_CLAIM_ROW_CITE));
  });

  it("a cited picture's caption names its document by title and file name", () => {
    const { container } = wrap(
      <CitedPicture
        picture={{
          cite_id: 1,
          chunk_id: "k",
          url: "/derived/pages/a/0001-f01.png",
          page: 1,
          page_url: null,
          label: null,
        }}
        sourceTitle={FILE}
        displayTitle={TITLE}
      />,
    );
    expectBoth(container);
  });

  it("the inspector's delivered list carries the title beside the name the model saw", () => {
    const [it0] = deliveredFromCitations(
      [{ ...WIRE_CHUNK_CITE, title: FILE, display_title: TITLE }],
      new Map(),
    );
    expect([it0.title, it0.displayTitle]).toEqual([FILE, TITLE]);
  });
});

describe("page and marker sources", () => {
  const source = {
    claim_id: "c1",
    cluster_id: null,
    primary: true,
    advisory: false,
    doc_id: "d1",
    doc_title: FILE,
    display_title: TITLE,
    chunk_id: "k1",
    span_start: 0,
    span_end: 4,
    excerpt: "synthetic excerpt",
    language: "en",
    page: null,
  } as PageSource;

  it("the sources drawer, and the passage opened from it", async () => {
    vi.mocked(getPageSources).mockResolvedValue({
      page_id: "p",
      marker: "c:1",
      sources: [source],
      truncated: false,
    });
    wrap(<SourcesDrawer pageId="p" marker="c:1" onClose={() => {}} />);
    await screen.findByText(TITLE);
    expectBoth(screen.getByRole("list", { name: "Source documents" }));
    fireEvent.click(screen.getByRole("button", { name: "Open passage" }));
    const heading = await screen.findByRole("heading", { name: new RegExp(TITLE) });
    expectBoth(heading);
    expect(heading.querySelector("bdi")?.getAttribute("dir")).toBe("auto");
    expect(await screen.findByText("synthetic", { selector: "mark" })).toBeTruthy();
  });

  it("the sources behind a knowledge page's paragraph", async () => {
    vi.mocked(api).mockResolvedValue({ markdown: "# T\n\nLead [[c:abc]].\n" });
    vi.mocked(getPageSources).mockResolvedValue({
      page_id: "p",
      marker: "c:abc",
      sources: [source],
      truncated: false,
    });
    wrap(
      <SourcePassageModal
        target={{ kind: "page", citeId: 1, pageId: "p", title: "Topic", pageKind: "topic" }}
        onClose={() => {}}
      />,
    );
    await screen.findByText(TITLE);
    expectBoth(screen.getByRole("region", { name: "Sources behind this paragraph" }));
  });
});

describe("review and admin screens", () => {
  it("a conflict's poles", () => {
    render(
      <TensionTable
        tensions={[
          { tension_id: "t1", entity_ids: [], impact: 1, status: "open" } as never as Tension,
        ]}
        expandedPoles={{
          t1: [
            {
              claim_id: "c",
              quote: "q",
              value_raw: "v",
              modality: "m",
              polarity: "p",
              doc_id: "d",
              doc_title: FILE,
              display_title: TITLE,
              authority_tier: 1,
              advisory: false,
            },
          ],
        }}
        onToggle={() => {}}
      />,
    );
    expectBoth(screen.getByRole("table"));
  });

  it("a review item's poles", () => {
    const pole = { claim_id: "c", quote: "q", value_raw: "v", modality: "m", polarity: "p" };
    const item: QueueItem = {
      item_id: "i",
      kind: "supersession",
      ref: {},
      impact: 1,
      status: "open",
    };
    const { container } = render(
      <ReviewPreview
        item={item}
        preview={{
          item_id: "i",
          kind: "supersession",
          ref: {},
          poles: [
            {
              ...pole,
              doc_id: "d",
              doc_title: FILE,
              display_title: TITLE,
              authority_tier: 1,
              advisory: false,
            },
          ],
        }}
        busy={false}
        onDecide={() => {}}
        onPublish={() => {}}
        onKeep={() => {}}
      />,
    );
    expectBoth(container);
  });

  it("the quarantine list", () => {
    render(
      <QuarantineTable
        docs={[
          {
            doc_id: "d",
            filename: FILE,
            display_title: TITLE,
            status: "quarantined",
            quarantine_code: null,
            quarantined_at: null,
            extract_gate: null,
            flagged_at: null,
            regions: [],
            chunk_count: 1,
          },
        ]}
        onRerun={() => {}}
      />,
    );
    expectBoth(screen.getByRole("table", { name: "Quarantined documents" }));
  });

  it("the probe's document search and its selection", async () => {
    vi.mocked(searchDocuments).mockResolvedValue([
      { doc_id: "d", filename: FILE, title: null, display_title: TITLE, status: "active" },
    ]);
    const { container } = render(<ProbeForm traceId="t" debounceMs={0} />);
    fireEvent.change(screen.getByLabelText(/document/i), { target: { value: "x" } });
    const hit = await screen.findByRole("button", { name: new RegExp(FILE) });
    expectBoth(hit);
    fireEvent.click(hit);
    expectBoth(container);
  });

  const row: AdminDocument = {
    doc_id: "d-1",
    filename: FILE,
    title: null,
    display_title: TITLE,
    status: "active",
    source_type: "pdf",
    language: "fa",
    ingested_at: null,
    passages: 1,
    supersedes: null,
    version_kept_of: null,
    waiting: null,
  };
  const list = (d: AdminDocument) => ({
    documents: [d],
    total: 1,
    offset: 0,
    limit: 50,
    removal: { enabled: false, max_batch: 1, pending_rules: [] },
  });

  it("the document list", async () => {
    vi.mocked(api).mockResolvedValue(list(row));
    wrap(<Documents />);
    await screen.findByText(TITLE);
    expectBoth(screen.getByRole("table", { name: "Documents" }));
  });

  it("a waiting version", async () => {
    const waiting = { old: null, held: true, item_id: null, overtaken: false, arrived: "x" };
    vi.mocked(api).mockResolvedValue(list({ ...row, waiting }));
    render(<WaitingVersions removal={undefined} onChanged={() => {}} />);
    expect((await screen.findByText(new RegExp(TITLE))).textContent).toBe(docNameText(FILE, TITLE));
  });
});

describe("an older title in the document list (documents.title)", () => {
  const OLD = "Older synthetic title";
  it("never takes the file name's place beside a shown title; alone it stays the name", () => {
    const d = { doc_id: "d-1", title: OLD, filename: FILE };
    expect(docFileLabel({ ...d, display_title: TITLE })).toBe(FILE);
    expect(docFileLabel(d)).toBe(OLD);
    expect(docFileLabel({ ...d, filename: null, display_title: TITLE })).toBe(OLD);
    expect(docFileLabel({ ...d, title: null })).toBe(FILE);
    expect(docFileLabel({ ...d, title: null, filename: null })).toBe("d-1");
  });

  it("the list and a waiting version show the title and the file name", async () => {
    const waiting = { old: null, held: true, item_id: null, overtaken: false, arrived: "x" };
    vi.mocked(api).mockResolvedValue({
      documents: [
        {
          doc_id: "d-1",
          filename: FILE,
          title: OLD,
          display_title: TITLE,
          status: "active",
          source_type: "pdf",
          language: "fa",
          ingested_at: null,
          passages: 1,
          supersedes: null,
          version_kept_of: null,
          waiting,
        },
      ],
      total: 1,
      offset: 0,
      limit: 50,
      removal: { enabled: false, max_batch: 1, pending_rules: [] },
    });
    wrap(<Documents />);
    const table = await screen.findByRole("table", { name: "Documents" });
    expectBoth(table);
    cleanup();
    render(<WaitingVersions removal={undefined} onChanged={() => {}} />);
    expect((await screen.findByText(new RegExp(TITLE))).textContent).toBe(docNameText(FILE, TITLE));
  });
});

describe("my documents", () => {
  it("the list and the delete question", async () => {
    vi.mocked(getMyStore).mockResolvedValue(
      storeView({
        documents_total: 1,
        documents: [storeDoc({ doc_id: "d", filename: FILE, display_title: TITLE })],
      }),
    );
    wrap(<MyDocuments />);
    await screen.findByText(TITLE);
    expectBoth(screen.getAllByRole("row")[1]);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expectBoth(screen.getByRole("dialog"));
  });
});
