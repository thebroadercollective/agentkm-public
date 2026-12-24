// Admin Users — Personal User Stores (session 142 lane E-UI, PUS-T5.3): the store toggle and quota, the numbers view
// (no free-text field ever rendered), and the user-delete confirm that names and SENDS the three confirm values.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MiB, storeNumbers } from "../../api/storeFixtures";
import type { AdminUserRow } from "../../api/types";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, listAdminUsers: vi.fn(), setUserAdjudicate: vi.fn() };
});
vi.mock("../../api/store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/store")>();
  return { ...actual, setUserStore: vi.fn(), getUserStore: vi.fn(), deleteUser: vi.fn() };
});
import { listAdminUsers } from "../../api/client";
import * as storeApi from "../../api/store";

import { Users } from "./Users";
import { confirmEcho } from "./UserStore";

const list = vi.mocked(listAdminUsers);
const api = vi.mocked(storeApi);

const BOB: AdminUserRow = {
  user_id: "u-bob",
  display: "Bob Synthetic",
  role: "user",
  can_adjudicate: false,
  store: { enabled: true, frozen: false, quota_mb: 500, bytes_used: 37 * MiB + 5 },
};
const CAROL: AdminUserRow = {
  user_id: "u-carol",
  display: "Carol Synthetic",
  role: "user",
  can_adjudicate: false,
  store: null,
};
const DAN: AdminUserRow = {
  user_id: "u-dan",
  display: "Dan Synthetic",
  role: "user",
  can_adjudicate: false,
  store: { enabled: false, frozen: true, quota_mb: 100, bytes_used: 0 },
};

beforeEach(() => {
  list.mockResolvedValue([BOB, CAROL, DAN]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function row(name: string): HTMLElement {
  return screen.getByText(name).closest("tr") as HTMLElement;
}

async function mounted() {
  render(<Users />);
  await screen.findByText("Bob Synthetic");
}

describe("the store column", () => {
  it("reads On with usage, No store, or Switched off", async () => {
    await mounted();
    expect(within(row("Bob Synthetic")).getByText("On")).toBeTruthy();
    expect(within(row("Bob Synthetic")).getByText("38 MB of 500 MB")).toBeTruthy();
    expect(within(row("Carol Synthetic")).getByText("No store")).toBeTruthy();
    expect(within(row("Dan Synthetic")).getByText("Switched off")).toBeTruthy();
    expect(within(row("Carol Synthetic")).queryByRole("button", { name: "Numbers" })).toBeNull();
  });
});

describe("the store toggle and quota", () => {
  it("a new store needs a quota and an audit note, then is enabled with them", async () => {
    api.setUserStore.mockResolvedValue({
      user_id: "u-carol",
      store: {
        store_id: "u:" + "0".repeat(32),
        enabled: true,
        frozen: false,
        quota_mb: 250,
        created_at: null,
        indexes_ready: false,
        purge_requested: false,
      },
    });
    await mounted();
    fireEvent.click(within(row("Carol Synthetic")).getByRole("button", { name: "Set up store" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Audit note"), { target: { value: "pilot" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(within(dialog).getByText("A new store needs a quota.")).toBeTruthy();
    expect(api.setUserStore).not.toHaveBeenCalled();
    fireEvent.change(within(dialog).getByLabelText("Quota (MB)"), { target: { value: "250" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    });
    expect(api.setUserStore).toHaveBeenCalledWith("u-carol", {
      enabled: true,
      quota_mb: 250,
      note: "pilot",
    });
    expect(
      await screen.findByText(/Carol Synthetic: personal store on, quota 250 MB/),
    ).toBeTruthy();
  });

  it("switching a store off sends enabled false (freeze: nothing is deleted)", async () => {
    api.setUserStore.mockResolvedValue({
      user_id: "u-bob",
      store: {
        store_id: "u:" + "1".repeat(32),
        enabled: false,
        frozen: true,
        quota_mb: 500,
        created_at: null,
        indexes_ready: true,
        purge_requested: false,
      },
    });
    await mounted();
    fireEvent.click(within(row("Bob Synthetic")).getByRole("button", { name: "Store settings" }));
    const dialog = screen.getByRole("dialog");
    const box = within(dialog).getByRole("checkbox", {
      name: "Personal store on",
    }) as HTMLInputElement;
    expect(box.checked).toBe(true);
    fireEvent.click(box);
    fireEvent.change(within(dialog).getByLabelText("Audit note"), { target: { value: "leave" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    });
    expect(api.setUserStore).toHaveBeenCalledWith("u-bob", {
      enabled: false,
      quota_mb: 500,
      note: "leave",
    });
  });
});

describe("the numbers view (admins see metadata only, R-141b-3)", () => {
  it("shows the numbers and never renders a text field, even one the server might add", async () => {
    const planted = storeNumbers();
    (planted.stats as unknown as Record<string, unknown>).filename = "planted-secret-name.pdf";
    (planted as unknown as Record<string, unknown>).note = "planted free text";
    planted.failures = [
      { stage: "parse", reason_code: "PARSE_ERROR", n: 1 },
      { stage: "parse", reason_code: "a planted sentence of content", n: 2 },
    ];
    api.getUserStore.mockResolvedValue(planted);
    await mounted();
    fireEvent.click(within(row("Bob Synthetic")).getByRole("button", { name: "Numbers" }));
    const view = await screen.findByTestId("store-numbers");
    await waitFor(() => expect(view.textContent).toMatch(/38 MB used of 500 MB/));
    expect(view.textContent).toMatch(/Documents12/);
    expect(view.textContent).toMatch(/PARSE_ERROR/);
    expect(view.textContent).not.toMatch(/planted/);
  });
});

describe("the user-delete confirm (C-C 3.5)", () => {
  it("names N documents and X MB, and sends the three confirm values", async () => {
    api.getUserStore.mockResolvedValue(storeNumbers());
    api.deleteUser.mockResolvedValue({ kind: "purge_pending" });
    await mounted();
    fireEvent.click(within(row("Bob Synthetic")).getByRole("button", { name: "Delete user" }));
    const dialog = screen.getByRole("dialog");
    expect((await within(dialog).findByTestId("delete-confirm-values")).textContent).toMatch(
      /12 documents, 37 MB/,
    );
    fireEvent.change(within(dialog).getByLabelText("Type the user id to confirm"), {
      target: { value: "u-bob" },
    });
    fireEvent.change(within(dialog).getByLabelText("Audit note"), {
      target: { value: "left the team" },
    });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Delete user" }));
    });
    expect(api.deleteUser).toHaveBeenCalledWith("u-bob", {
      confirm_user_id: "u-bob",
      confirm_doc_count: 12,
      confirm_bytes: 37 * MiB + 5,
      note: "left the team",
    });
    expect(await screen.findByText(/purge is queued; the user can no longer sign in/)).toBeTruthy();
  });

  it("refuses until the user id is typed", async () => {
    api.getUserStore.mockResolvedValue(storeNumbers());
    await mounted();
    fireEvent.click(within(row("Bob Synthetic")).getByRole("button", { name: "Delete user" }));
    const dialog = screen.getByRole("dialog");
    await within(dialog).findByTestId("delete-confirm-values");
    fireEvent.change(within(dialog).getByLabelText("Audit note"), { target: { value: "x" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete user" }));
    expect(within(dialog).getByText(/Type the user id \(u-bob\) to confirm/)).toBeTruthy();
    expect(api.deleteUser).not.toHaveBeenCalled();
  });

  it("a stale confirm shows the new numbers and the next confirm sends them", async () => {
    api.getUserStore.mockResolvedValue(storeNumbers());
    api.deleteUser
      .mockResolvedValueOnce({ kind: "stale_confirm", doc_count: 13, bytes_used: 40 * MiB })
      .mockResolvedValueOnce({ kind: "purge_pending" });
    await mounted();
    fireEvent.click(within(row("Bob Synthetic")).getByRole("button", { name: "Delete user" }));
    const dialog = screen.getByRole("dialog");
    await within(dialog).findByTestId("delete-confirm-values");
    fireEvent.change(within(dialog).getByLabelText("Type the user id to confirm"), {
      target: { value: "u-bob" },
    });
    fireEvent.change(within(dialog).getByLabelText("Audit note"), { target: { value: "n" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Delete user" }));
    });
    expect(within(dialog).getByText(/it now holds 13 documents, 40 MB/)).toBeTruthy();
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Delete user" }));
    });
    expect(api.deleteUser.mock.calls[1][1]).toMatchObject({
      confirm_doc_count: 13,
      confirm_bytes: 40 * MiB,
    });
  });

  it("a user without a store confirms 0 documents, 0 MB; deleting yourself is refused in words", async () => {
    api.getUserStore.mockResolvedValue(null);
    api.deleteUser.mockResolvedValue({ kind: "cannot_delete_self" });
    await mounted();
    fireEvent.click(within(row("Carol Synthetic")).getByRole("button", { name: "Delete user" }));
    const dialog = screen.getByRole("dialog");
    expect((await within(dialog).findByTestId("delete-confirm-values")).textContent).toMatch(
      /0 documents, 0 MB/,
    );
    fireEvent.change(within(dialog).getByLabelText("Type the user id to confirm"), {
      target: { value: "u-carol" },
    });
    fireEvent.change(within(dialog).getByLabelText("Audit note"), { target: { value: "n" } });
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "Delete user" }));
    });
    expect(api.deleteUser.mock.calls[0][1]).toMatchObject({
      confirm_doc_count: 0,
      confirm_bytes: 0,
    });
    expect(within(dialog).getByText("You cannot delete your own account.")).toBeTruthy();
  });

  it("the echo is the server's: MB rounded down, 'document' singular for one", () => {
    expect(confirmEcho(1, 2 * MiB - 1)).toBe("1 documents, 1 MB"); // km.api.users.confirm_echo, verbatim (NIT-1)
    expect(confirmEcho(12, 37 * MiB + 5)).toBe("12 documents, 37 MB");
  });
});

describe("the delete wrapper's outcomes", () => {
  it("maps 200 / 202 / 409 stale_confirm / 409 cannot_delete_self", async () => {
    const actual = await vi.importActual<typeof import("../../api/store")>("../../api/store");
    const json = (body: unknown, status: number) =>
      Promise.resolve(
        new Response(JSON.stringify(body), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
      );
    const f = vi
      .fn()
      .mockImplementationOnce(() => json({ status: "deleted" }, 200))
      .mockImplementationOnce(() => json({ status: "purge_pending" }, 202))
      .mockImplementationOnce(() =>
        json({ detail: "stale_confirm", doc_count: 3, bytes_used: 9 }, 409),
      )
      .mockImplementationOnce(() => json({ detail: "cannot_delete_self" }, 409));
    vi.stubGlobal("fetch", f);
    const body = { confirm_user_id: "u", confirm_doc_count: 0, confirm_bytes: 0, note: "n" };
    expect(await actual.deleteUser("u", body)).toEqual({ kind: "deleted" });
    expect(await actual.deleteUser("u", body)).toEqual({ kind: "purge_pending" });
    expect(await actual.deleteUser("u", body)).toEqual({
      kind: "stale_confirm",
      doc_count: 3,
      bytes_used: 9,
    });
    expect(await actual.deleteUser("u", body)).toEqual({ kind: "cannot_delete_self" });
    expect(JSON.parse(f.mock.calls[0][1].body as string)).toEqual(body);
    vi.unstubAllGlobals();
  });
});
