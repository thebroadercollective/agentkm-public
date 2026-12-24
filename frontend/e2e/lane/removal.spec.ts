// W11-DEL DEL-7 — the admin's document removal and "source removed" END TO END on a lane database (REVIEW-DEL7-code
// section 7, E-1 .. E-7; REVIEW-DEL7-wire E-8; BRIEF-DEL7-WIRE): DEL-6's real routes, this checkout's built SPA, synthetic rows only
// (tests/support/lane_e2e_api.py). The levers are the lane API's own (e2e/lane/harness.ts setLevers): OFF is the
// checkout's km.toml as shipped; ON exists in the lane only. Runs only under playwright.lane.config.ts.
import { expect, test, type Page, type Request } from "@playwright/test";

import type { Citation } from "../../src/api/types";
import { stubAsk } from "../fixtures";
import { type Seed, seedRecord, setLevers } from "./harness";

test.skip(
  process.env.KM_E2E_LANE_HARNESS !== "1",
  "the lane-database harness only (playwright.lane.config.ts)",
);
test.describe.configure({ mode: "serial" });

let seed: Seed;
test.beforeAll(() => {
  seed = seedRecord();
});

async function login(page: Page): Promise<void> {
  await page.goto("/login");
  await page.getByLabel("Username").fill(seed.login.display);
  await page.getByLabel("Password").fill(seed.login.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/ask$/);
}

async function openDocuments(page: Page): Promise<void> {
  await page.goto("/admin");
  await page.getByRole("tab", { name: "Documents" }).click();
  await expect(page.getByRole("table", { name: "Documents" })).toBeVisible();
}

/** The POST /admin/documents/remove requests the PAGE sends (the spec's own page.request calls are not page requests). */
function removeRequests(page: Page): Request[] {
  const got: Request[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && new URL(r.url()).pathname === "/admin/documents/remove")
      got.push(r);
  });
  return got;
}

/** The ids GET /admin/documents lists now (the server's own reading). */
async function listedIds(page: Page): Promise<Set<string>> {
  const r = await page.request.get("/admin/documents?limit=500&offset=0");
  expect(r.status()).toBe(200);
  const body = (await r.json()) as { documents: { doc_id: string }[] };
  return new Set(body.documents.map((d) => d.doc_id));
}

/** Removes documents through the route itself, with its own preview's counts (another admin, or the spec's setup). */
async function removeByRoute(page: Page, docIds: string[]): Promise<void> {
  const pv = await page.request.post("/admin/documents/preview", { data: { doc_ids: docIds } });
  expect(pv.status()).toBe(200);
  const { confirm_documents, confirm_passages } = await pv.json();
  const rm = await page.request.post("/admin/documents/remove", {
    data: { doc_ids: docIds, confirm_documents, confirm_passages },
  });
  expect(rm.status()).toBe(200);
}

/** The removal dialog's confirmation value: the number of documents the admin types back. */
async function confirmCount(page: Page): Promise<number> {
  const line = page
    .getByRole("dialog", { name: "Remove documents" })
    .getByTestId("removal-confirm-values");
  await expect(line).toBeVisible();
  const m = /This removes (\d+) documents?/.exec((await line.textContent()) ?? "");
  expect(m).not.toBeNull();
  return Number(m![1]);
}

test("E-5 every lever off: the list is read-only, no direction is offered, and the routes refuse", async ({
  page,
}) => {
  setLevers("off");
  await login(page);
  await openDocuments(page);
  await expect(
    page.getByText(
      "Removal is switched off on this server. The list is read-only; removing documents is not offered.",
    ),
  ).toBeVisible();
  await expect(page.getByRole("checkbox")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Remove selected/ })).toHaveCount(0);
  // the held versions are listed, and no direction is offered (REVIEW-DEL7 m-2 = DEL-6's gate)
  const waiting = page.getByRole("list", { name: "Waiting versions" });
  await expect(waiting.getByRole("listitem")).toHaveCount(4); // VR, VK, VD and VQ (E-7 accepts VQ before E-4)
  for (const radio of await waiting.getByRole("radio").all()) await expect(radio).toBeDisabled();
  for (const b of await waiting.getByRole("button", { name: "Direct…" }).all())
    await expect(b).toBeDisabled();
  await expect(waiting.getByText(/Removal is switched off on this server/).first()).toBeVisible();
  // the server holds the same line: every act refuses whole, nothing changes
  const direct = await page.request.post(`/admin/documents/${seed.held.VK}/direct`, {
    data: { direction: "keep_beside", seen_old: seed.worlds.VK.D1 },
  });
  expect(direct.status()).toBe(409);
  expect((await direct.json()).detail).toBe("removal_disabled");
  const remove = await page.request.post("/admin/documents/remove", {
    data: { doc_ids: [seed.worlds.A.D1], confirm_documents: 2, confirm_passages: 3 },
  });
  expect(remove.status()).toBe(409);
  expect((await remove.json()).detail).toBe("removal_disabled");
  const ids = await listedIds(page);
  for (const d of [seed.worlds.A.D1, seed.worlds.VK.D1, seed.held.VK])
    expect(ids.has(d)).toBe(true);
});

test("a request naming the personal scope is refused on all four routes (409 corpus_only)", async ({
  page,
}) => {
  setLevers("on");
  await login(page);
  const mine = { "X-KM-Scope": "mine" };
  const answers = [
    await page.request.get("/admin/documents", { headers: mine }),
    await page.request.post("/admin/documents/preview", {
      headers: mine,
      data: { doc_ids: [seed.worlds.A.D3] },
    }),
    await page.request.post("/admin/documents/remove", {
      headers: mine,
      data: { doc_ids: [seed.worlds.A.D3], confirm_documents: 1, confirm_passages: 0 },
    }),
    await page.request.post(`/admin/documents/${seed.held.VK}/direct`, {
      headers: mine,
      data: { direction: "keep_beside", seen_old: seed.worlds.VK.D1 },
    }),
  ];
  for (const r of answers) {
    expect(r.status()).toBe(409);
    expect((await r.json()).detail).toMatch(/^corpus_only/);
  }
  expect((await listedIds(page)).has(seed.worlds.A.D3)).toBe(true);
});

test("E-1 several documents removed in ONE action: preview counts, the typed count, one request, the per-document result", async ({
  page,
}) => {
  setLevers("on");
  const A = seed.worlds.A;
  await login(page);
  await openDocuments(page);
  const removes = removeRequests(page);
  await expect(page.getByText(/Removal is switched off/)).toHaveCount(0);
  await page.getByRole("checkbox", { name: `select ${A.D1}` }).check();
  await page.getByRole("checkbox", { name: `select ${A.D2}` }).check();
  await page.getByRole("button", { name: /Remove selected/ }).click();
  const dialog = page.getByRole("dialog", { name: "Remove documents" });
  const n = await confirmCount(page);
  expect(n).toBeGreaterThanOrEqual(2);
  const confirm = dialog.getByRole("button", { name: /^Remove \d+ documents?$/ });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Type the number of documents/).fill(String(n));
  await confirm.click();
  const results = dialog.getByRole("table", { name: "Removal results" });
  await expect(results).toBeVisible();
  expect(removes).toHaveLength(1);
  const sent = JSON.parse(removes[0].postData() ?? "{}");
  expect(sent.doc_ids).toEqual([A.D1, A.D2]);
  expect(sent.confirm_documents).toBe(n);
  // OI-1260: the server's id-set digest of what goes is sent back beside the counts
  expect(sent.confirm_digest).toMatch(/^[0-9a-f]{64}$/);
  await expect(results.getByRole("row").filter({ hasText: "Synthetic e2e A D1" })).toContainText(
    "Removed",
  );
  await expect(results.getByRole("row").filter({ hasText: "Synthetic e2e A D2" })).toContainText(
    "Removed",
  );
  await expect(
    results.getByText("Removed with the document it is attached to").first(),
  ).toBeVisible();
  // every result row is shown and every document of the request left the store
  const rows = (await results.getByRole("row").count()) - 1;
  await expect(dialog).toContainText(`${rows} of ${rows} documents removed.`);
  // REVIEW-DEL7-wire F-1: the confirmation counts the whole request (a child both requested documents link
  // included), so what the admin confirmed is what went
  expect(rows).toBe(n);
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.getByRole("checkbox", { name: `select ${A.D1}` })).toHaveCount(0);
  const ids = await listedIds(page);
  for (const d of [A.D1, A.D2, A.C1, A.C2]) expect(ids.has(d)).toBe(false);
  expect(ids.has(A.D3)).toBe(true);
});

test("E-3 + E-2 the stale path: a document removed between preview and confirm is refused whole, read again, and then reads Already gone", async ({
  page,
}) => {
  setLevers("on");
  const B = seed.worlds.B;
  await login(page);
  await openDocuments(page);
  const removes = removeRequests(page);
  // D1 with its attachment child C1, and D2; C1 is also selected on its own
  for (const d of [B.C1, B.D1, B.D2]) {
    await page.getByRole("checkbox", { name: `select ${d}` }).check();
  }
  await page.getByRole("button", { name: /Remove selected/ }).click();
  const dialog = page.getByRole("dialog", { name: "Remove documents" });
  const first = await confirmCount(page);
  // meanwhile another admin removes the attachment child: the counts the admin was shown no longer hold
  // (e2e run 2: removing D2 instead left both counts EQUAL by chance, 3 documents and 4 passages, and the request passed
  // with a different set of documents: the confirmation is the two counts, as A45.2 rules)
  await removeByRoute(page, [B.C1]);
  await dialog.getByLabel(/Type the number of documents/).fill(String(first));
  await dialog.getByRole("button", { name: /^Remove \d+ documents?$/ }).click();
  await expect(
    dialog.getByText(/the counts you confirmed no longer hold\. Nothing was removed/),
  ).toBeVisible();
  // the preview was read again: the server's values now, the gone document named
  const now = await (
    await page.request.post("/admin/documents/preview", {
      data: { doc_ids: [B.C1, B.D1, B.D2] },
    })
  ).json();
  expect(now.confirm_documents).toBeLessThan(first);
  await expect(dialog.getByTestId("removal-confirm-values")).toContainText(
    `This removes ${now.confirm_documents} document`,
  );
  await expect(
    dialog
      .getByRole("list", { name: "What would be removed" })
      .getByRole("listitem")
      .filter({ hasText: "already gone" }),
  ).toHaveCount(1);
  await expect(dialog.getByLabel(/Type the number of documents/)).toHaveValue("");
  await dialog.getByLabel(/Type the number of documents/).fill(String(now.confirm_documents));
  await dialog.getByRole("button", { name: /^Remove \d+ documents?$/ }).click();
  const results = dialog.getByRole("table", { name: "Removal results" });
  await expect(results).toBeVisible();
  // E-2: the document already gone reads so; nothing of it changed
  await expect(results.getByRole("row").filter({ hasText: "Synthetic e2e B C1" })).toContainText(
    "Already gone (nothing to remove)",
  );
  for (const d of ["D1", "D2"]) {
    await expect(
      results.getByRole("row").filter({ hasText: `Synthetic e2e B ${d}` }),
    ).toContainText("Removed");
  }
  expect(removes).toHaveLength(2);
  expect(JSON.parse(removes[1].postData() ?? "{}").confirm_documents).toBe(now.confirm_documents);
  const ids = await listedIds(page);
  for (const d of [B.C1, B.D1, B.D2]) expect(ids.has(d)).toBe(false);
});

test("E-8 a refusal reaches the admin in words and nothing reads as done: the lever turned off after the dialogs opened", async ({
  page,
}) => {
  // REVIEW-DEL7-wire: E-1 .. E-6 drive only acts the server carries out; this drives a refusal THROUGH THE SCREEN
  // (a 409 the server answers to the SPA's own request), for the removal and for a direction.
  setLevers("on");
  const { A } = seed.worlds;
  await login(page);
  await openDocuments(page);
  const removes = removeRequests(page);
  await page.getByRole("checkbox", { name: `select ${A.D3}` }).check();
  await page.getByRole("button", { name: /Remove selected/ }).click();
  const dialog = page.getByRole("dialog", { name: "Remove documents" });
  const n = await confirmCount(page);
  await dialog.getByLabel(/Type the number of documents/).fill(String(n));
  setLevers("off");
  await dialog.getByRole("button", { name: /^Remove \d+ documents?$/ }).click();
  await expect(
    dialog.getByText("Removal is switched off on this server. Nothing was removed."),
  ).toBeVisible();
  await expect(dialog.getByRole("table", { name: "Removal results" })).toHaveCount(0);
  expect(removes).toHaveLength(1);
  await dialog.getByRole("button", { name: "Cancel" }).click();

  setLevers("on");
  await openDocuments(page);
  const waiting = page.getByRole("list", { name: "Waiting versions" });
  const item = waiting.getByRole("listitem").filter({ hasText: "Synthetic e2e VK newer" });
  await item.getByRole("radio", { name: /Keep beside/ }).check();
  await item.getByRole("button", { name: "Direct…" }).click();
  const direct = page.getByRole("dialog", { name: "Direct the newer version" });
  await expect(direct).toContainText("nothing is removed");
  setLevers("off");
  await direct.getByRole("button", { name: "Keep both" }).click();
  await expect(direct.getByText(/Removal is switched off on this server/)).toBeVisible();
  await expect(page.getByText(/Kept both: the newer version enters processing/)).toHaveCount(0);
  await direct.getByRole("button", { name: "Cancel" }).click();

  // the server's reading: nothing changed
  setLevers("on");
  expect((await listedIds(page)).has(A.D3)).toBe(true);
  const held = await (
    await page.request.get("/admin/documents?held=true&limit=500&offset=0")
  ).json();
  expect((held.documents as { doc_id: string }[]).map((d) => d.doc_id)).toContain(seed.held.VK);
});

test("E-7 the review queue's corpus version accept posts the two counts its preview shows, and the stored version is replaced", async ({
  page,
}) => {
  // REVIEW-DEL7-wire m-4 (REVIEW-DEL7-code section 7 E-7; K3 L6 AL-6.6, REVIEW-L6 m-10): intake's {new, old} item of a
  // HELD newer version, accepted in the REVIEW QUEUE. Accepting removes the stored version, so the SPA asks once and
  // posts the two counts the item's preview showed (A45.2); the server's direction removes the stored version with its
  // attachment unit, lets the newer version in and decides the item. A bare accept is refused (422) and wrong counts
  // are refused stale (409): either way nothing changes and this test fails. Runs before E-4 (which counts what waits).
  setLevers("on");
  const VQ = seed.worlds.VQ;
  const itemId = seed.items.VQ;
  await login(page);
  // the server's own reading of what accepting removes: D1 with its attachment child C1 (C2 stays: D2 still links it)
  const pv = await page.request.get(`/admin/review/${itemId}/preview`);
  expect(pv.status()).toBe(200);
  const rep = (await pv.json()).replace as {
    new: string;
    old: string;
    held: boolean;
    old_exists: boolean;
    confirm_documents: number;
    confirm_passages: number;
    confirm_digest: string;
  };
  expect(rep).toMatchObject({ new: seed.held.VQ, old: VQ.D1, held: true, old_exists: true });
  expect([rep.confirm_documents, rep.confirm_passages]).toEqual([2, 3]);
  expect(rep.confirm_digest).toMatch(/^[0-9a-f]{64}$/); // OI-1260
  const decides: Request[] = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && new URL(r.url()).pathname === `/admin/review/${itemId}/decide`)
      decides.push(r);
  });

  // through the nav link, as an admin reaches it (the signed-in user already known): a full page load at /review first
  // fetches the page_diff kind alone until /auth/me answers, and that response can land after the all-kinds one (a
  // pre-existing race in Review.tsx's load, seen in lane e2e run e7-1: an empty queue)
  await page.getByRole("link", { name: "Review" }).click();
  await expect(page).toHaveURL(/\/review$/);
  await expect(page.getByRole("heading", { name: "Review queue" })).toBeVisible();
  const select = page.getByRole("checkbox", { name: `select ${itemId}` });
  await expect(select).toBeDisabled(); // a version item never joins a batch
  const row = page
    .getByRole("table", { name: "Review queue" })
    .getByRole("row")
    .filter({ has: select });
  await expect(row).toContainText("newer version of a stored document");
  await row.click();
  await expect(page.getByTestId("version-replace")).toContainText(
    "It removes 2 documents (attachments included) with 3 passages",
  );
  await page.getByRole("button", { name: "Accept", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Replace the stored version" });
  await expect(dialog.getByTestId("replace-confirm-values")).toContainText(
    "2 documents with 3 passages",
  );
  expect(decides).toHaveLength(0); // it asks first
  await dialog.getByRole("button", { name: "Replace the stored version" }).click();
  await expect(
    page.getByText(
      "Replaced: the stored version was removed and the newer version enters processing.",
    ),
  ).toBeVisible();
  await expect(dialog).toHaveCount(0);
  await expect(select).toHaveCount(0);
  // ONE accept, carrying the two counts and (OI-1260) the id-set digest the preview showed
  expect(decides).toHaveLength(1);
  expect(JSON.parse(decides[0].postData() ?? "{}")).toEqual({
    action: "accept",
    confirm_documents: rep.confirm_documents,
    confirm_passages: rep.confirm_passages,
    confirm_digest: rep.confirm_digest,
  });

  // the server's reading: the stored version and its attachment child gone, the newer version in, the item decided
  const r = await page.request.get("/admin/documents?limit=500&offset=0");
  const docs = new Map(
    ((await r.json()).documents as { doc_id: string; waiting: unknown }[]).map((d) => [
      d.doc_id,
      d,
    ]),
  );
  expect(docs.has(VQ.D1)).toBe(false);
  expect(docs.has(VQ.C1)).toBe(false);
  expect(docs.has(VQ.C2)).toBe(true);
  expect(docs.get(seed.held.VQ)?.waiting).toBeNull();
  const listed = async (status: string) =>
    (
      (await (
        await page.request.get(`/admin/review?kind=supersession&status=${status}&limit=500`)
      ).json()) as { item_id: string }[]
    ).map((i) => i.item_id);
  expect(await listed("open")).not.toContain(itemId);
  expect(await listed("decided")).toContain(itemId);
});

test("E-4 a held version directed each way: replace (the default), keep beside, discard; the outcome on the list", async ({
  page,
}) => {
  setLevers("on");
  const { VR, VK, VD } = seed.worlds;
  await login(page);
  await openDocuments(page);
  const waiting = page.getByRole("list", { name: "Waiting versions" });
  const item = (name: string) =>
    waiting.getByRole("listitem").filter({ hasText: `Synthetic e2e ${name} newer` });
  await expect(waiting.getByRole("listitem")).toHaveCount(3);
  const direct = page.getByRole("dialog", { name: "Direct the newer version" });

  // REPLACE, the default: the stored version goes, with its counts
  await expect(item("VR")).toContainText("newer version of Synthetic e2e VR D1");
  await expect(item("VR").getByRole("radio", { name: /Replace/ })).toBeChecked();
  await item("VR").getByRole("button", { name: "Direct…" }).click();
  await expect(direct).toContainText(
    /Replace removes the stored version from the knowledge base: \d+ documents? with \d+ passages?/,
  );
  await direct.getByRole("button", { name: "Replace the stored version" }).click();
  await expect(page.getByText(/Replaced: the stored version was removed/)).toBeVisible();
  await expect(item("VR")).toHaveCount(0);

  // KEEP BESIDE: nothing removed
  await item("VK")
    .getByRole("radio", { name: /Keep beside/ })
    .check();
  await item("VK").getByRole("button", { name: "Direct…" }).click();
  await expect(direct).toContainText("nothing is removed");
  await direct.getByRole("button", { name: "Keep both" }).click();
  await expect(page.getByText(/Kept both: the newer version enters processing/)).toBeVisible();

  // DISCARD: the newer version goes, with its counts
  await item("VD")
    .getByRole("radio", { name: /Discard/ })
    .check();
  await item("VD").getByRole("button", { name: "Direct…" }).click();
  await expect(direct).toContainText(
    /Discard removes the newer version \(1 document with 0 passages\)/,
  );
  await direct.getByRole("button", { name: "Discard the newer version" }).click();
  await expect(page.getByText(/Discarded: the newer version was removed/)).toBeVisible();
  // nothing waits any more: no section
  await expect(page.getByRole("list", { name: "Waiting versions" })).toHaveCount(0);

  // the server's reading of each outcome
  const r = await page.request.get("/admin/documents?limit=500&offset=0");
  const docs = new Map(
    (
      (await r.json()).documents as {
        doc_id: string;
        version_kept_of: string | null;
        waiting: unknown;
      }[]
    ).map((d) => [d.doc_id, d]),
  );
  expect(docs.has(VR.D1)).toBe(false); // replaced: the stored version removed
  expect(docs.get(seed.held.VR)?.waiting).toBeNull(); // ... and the newer one let in
  expect(docs.get(VK.D1)?.version_kept_of).toBe(seed.held.VK); // kept beside the newer one
  expect(docs.get(seed.held.VK)?.waiting).toBeNull();
  expect(docs.has(seed.held.VD)).toBe(false); // discarded
  expect(docs.has(VD.D1)).toBe(true); // ... the stored version stays
  const held = await (
    await page.request.get("/admin/documents?held=true&limit=500&offset=0")
  ).json();
  expect(held.total).toBe(0);
});

test("E-6 'source removed': the page history and its marker, and a past answer's citations, after a removal", async ({
  page,
}) => {
  setLevers("on");
  const S = seed.worlds.S;
  await login(page);

  // BEFORE: the current revision's marker has its source; only the old revision cites a gone fact
  await page.goto(`/pages/${seed.page.page_id}`);
  const revisions = page.getByRole("table", { name: "Revisions" });
  await expect(revisions.getByRole("row")).toHaveCount(3);
  await expect(revisions.getByRole("row").nth(1)).not.toContainText("source removed or updated");
  await expect(revisions.getByRole("row").nth(2)).toContainText("source removed or updated");
  await page.getByRole("button", { name: "[claim]" }).click();
  await expect(
    page.getByRole("list", { name: "Source documents" }).getByRole("listitem"),
  ).toHaveCount(1);
  await page.keyboard.press("Escape");

  await removeByRoute(page, [S.D1]);

  // AFTER (K3 L6's page line, live on this tree: AL-6.2, R-147-73): the current revision cited a removed fact, so the
  // page is taken off (its rebuild is queued; no worker runs here) and no published page shows the removed fact's
  // marker; every revision is kept, and both are marked
  await page.reload();
  await expect(page.getByText("No published revision yet.")).toBeVisible();
  await expect(page.getByRole("button", { name: "[claim]" })).toHaveCount(0);
  await expect(revisions.getByRole("row")).toHaveCount(3);
  await expect(revisions.getByRole("row").nth(1)).toContainText("source removed or updated");
  await expect(revisions.getByRole("row").nth(2)).toContainText("source removed or updated");

  // A marker whose fact left the store WITHOUT a removal (a re-extraction: the "updated" case) on a page that stays
  // published says the source left (DEL-6 C-8), never "No sources found". That page's state is the lever-off /
  // pre-flip one ([graph.pages].withdraw_on_nonpublish off, as shipped): once the lever is on, a new re-extraction takes
  // such a page off at its commit (REVIEW-DEL7-landing n-2)
  await page.goto(`/pages/${seed.updated_page.page_id}`);
  await page.getByRole("button", { name: "[claim]" }).click();
  await expect(page.getByText("Source removed or updated", { exact: true })).toBeVisible();
  await expect(page.getByText(/No sources found/)).toHaveCount(0);
  await page.keyboard.press("Escape");

  // A past answer (the /ask stream is stubbed: no model call; the chunk views are the real route): a passage of the
  // removed document, a passage gone from a document that stays, and a synthesis cite that names no document
  const citations: Citation[] = [
    {
      cite_id: 1,
      chunk_id: S.c1,
      doc_id: S.D1,
      doc_title: "Synthetic e2e S D1",
      page: null,
      char_start: 0,
      char_end: 5,
      visual: false,
    },
    {
      cite_id: 2,
      chunk_id: "00000000-0000-4000-8000-00000000e2e6",
      doc_id: S.D2,
      doc_title: "Synthetic e2e S D2",
      page: null,
      char_start: 0,
      char_end: 5,
      visual: false,
    },
    {
      cite_id: 3,
      kind: "chunk",
      ref_id: S.c2,
      title: "Synthetic e2e S D1",
      page_kind: null,
      source_type: "other",
      language: "en",
      page: null,
      visual: false,
    },
  ];
  // today's single-turn page (the stub speaks its stream); the conversation lever is the server's, read through
  await page.route("**/ask/languages", async (route) => {
    const res = await route.fetch();
    const body = await res.json();
    delete body.conversations;
    await route.fulfill({ response: res, json: body });
  });
  await stubAsk(page, { markdown: "Synthetic e2e answer [1] [2] [3].", citations });
  const views: string[] = [];
  page.on("request", (r) => {
    if (new URL(r.url()).pathname.startsWith("/chunks/")) views.push(r.url());
  });
  await page.goto("/ask");
  await page.getByRole("textbox", { name: "Ask the corpus" }).fill("synthetic e2e question");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const gone = page.getByTestId("source-gone");
  await expect(gone).toHaveCount(3);
  await expect(gone.filter({ hasText: /^Source removed\. An administrator removed/ })).toHaveCount(
    1,
  );
  await expect(gone.filter({ hasText: /^Source updated\./ })).toHaveCount(1);
  await expect(gone.filter({ hasText: /^Source removed or updated\./ })).toHaveCount(1);
  await expect(page.getByText(/could not be loaded/)).toHaveCount(0);
  const byChunk = new Map(views.map((u) => [new URL(u).pathname.split("/")[2], new URL(u)]));
  expect(byChunk.get(S.c1)?.searchParams.get("doc_id")).toBe(S.D1);
  expect(byChunk.get("00000000-0000-4000-8000-00000000e2e6")?.searchParams.get("doc_id")).toBe(
    S.D2,
  );
  expect(byChunk.get(S.c2)?.search).toBe("");
});
