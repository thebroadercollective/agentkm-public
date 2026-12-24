import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AdminUserRow } from "../../api/types";
import { Users } from "./Users";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    listAdminUsers: vi.fn(),
    setUserAdjudicate: vi.fn(),
  };
});
import { ApiError, listAdminUsers, setUserAdjudicate } from "../../api/client";

const listMock = vi.mocked(listAdminUsers);
const setMock = vi.mocked(setUserAdjudicate);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const ADMIN: AdminUserRow = {
  user_id: "u-admin",
  display: "Alice Admin",
  role: "admin",
  can_adjudicate: true,
};
const PLAIN: AdminUserRow = {
  user_id: "u-bob",
  display: "Bob Reviewer",
  role: "user",
  can_adjudicate: false,
};
/** display=null → the row must fall back to user_id. */
const ANON: AdminUserRow = {
  user_id: "u-nodisplay",
  display: null,
  role: "user",
  can_adjudicate: false,
};

/** Locate a table row by any of its visible text, then scope queries to it. */
function rowByText(text: string): HTMLElement {
  return screen.getByText(text).closest("tr") as HTMLElement;
}

describe("Users tab — states", () => {
  it("shows a spinner while the initial fetch is in flight", async () => {
    let resolve: (rows: AdminUserRow[]) => void = () => {};
    listMock.mockReturnValue(new Promise((res) => (resolve = res)));
    render(<Users />);
    expect(screen.getByRole("status", { name: /Loading users/i })).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    await act(async () => resolve([]));
  });

  it("empty roster renders the table's built-in empty message", async () => {
    listMock.mockResolvedValue([]);
    render(<Users />);
    await screen.findByText(/No users yet\./);
  });

  it("error renders a retry action that re-fetches", async () => {
    listMock.mockRejectedValueOnce(new Error("connection refused"));
    render(<Users />);
    await screen.findByText(/Couldn't load users/);
    expect(screen.getByText(/connection refused/)).toBeTruthy();

    listMock.mockResolvedValueOnce([PLAIN]);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("Bob Reviewer");
  });

  it("403 self-gates to an admin-only message, not the table", async () => {
    listMock.mockRejectedValue(new ApiError(403, "admin role required"));
    render(<Users />);
    await screen.findByText(/Admin role required/);
    expect(screen.queryByRole("table")).toBeNull();
  });
});

describe("Users tab — list rendering", () => {
  it("renders role, the can_adjudicate badge, and falls back to user_id when display is null", async () => {
    listMock.mockResolvedValue([ADMIN, PLAIN, ANON]);
    render(<Users />);
    await screen.findByText("Alice Admin");

    // can_adjudicate=true → capability badge; false → "Not granted".
    const adminRow = rowByText("Alice Admin");
    expect(within(adminRow).getByText("Can adjudicate")).toBeTruthy();
    expect(within(adminRow).getByText("admin")).toBeTruthy();

    const bobRow = rowByText("Bob Reviewer");
    expect(within(bobRow).getByText("Not granted")).toBeTruthy();
    expect(within(bobRow).getByText("user")).toBeTruthy();

    // display=null → the opaque user_id is shown instead.
    expect(screen.getByText("u-nodisplay")).toBeTruthy();
  });

  it("the action button reads Grant for a non-adjudicator and Revoke for an adjudicator", async () => {
    listMock.mockResolvedValue([ADMIN, PLAIN]);
    render(<Users />);
    await screen.findByText("Alice Admin");
    expect(within(rowByText("Bob Reviewer")).getByRole("button", { name: "Grant" })).toBeTruthy();
    expect(within(rowByText("Alice Admin")).getByRole("button", { name: "Revoke" })).toBeTruthy();
  });
});

describe("Users tab — grant / revoke", () => {
  it("the confirm dialog surfaces that the change is audited and is a capability, not a role", async () => {
    listMock.mockResolvedValue([PLAIN]);
    render(<Users />);
    await screen.findByText("Bob Reviewer");
    fireEvent.click(within(rowByText("Bob Reviewer")).getByRole("button", { name: "Grant" }));

    const dialog = await screen.findByRole("dialog", { name: "Grant adjudication" });
    expect(within(dialog).getByText(/capability, not a role/i)).toBeTruthy();
    expect(within(dialog).getByText(/recorded in the audit log/i)).toBeTruthy();
  });

  it("blocks the grant until an audit note is entered, then calls setUserAdjudicate(id, true, note)", async () => {
    listMock.mockResolvedValue([PLAIN]);
    setMock.mockResolvedValue({ ...PLAIN, can_adjudicate: true });
    render(<Users />);
    await screen.findByText("Bob Reviewer");
    fireEvent.click(within(rowByText("Bob Reviewer")).getByRole("button", { name: "Grant" }));

    const dialog = await screen.findByRole("dialog", { name: "Grant adjudication" });
    // Submitting with no note is rejected client-side; the API is never called.
    fireEvent.click(within(dialog).getByRole("button", { name: "Grant" }));
    expect(await within(dialog).findByText(/audit note is required/i)).toBeTruthy();
    expect(setMock).not.toHaveBeenCalled();

    fireEvent.change(within(dialog).getByLabelText("Audit note"), {
      target: { value: "Bob owns the pump-spec corpus." },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Grant" }));

    await waitFor(() =>
      expect(setMock).toHaveBeenCalledWith("u-bob", true, "Bob owns the pump-spec corpus."),
    );
  });

  it("reflects the returned row (badge + button flip) and shows an audited confirmation", async () => {
    listMock.mockResolvedValue([PLAIN]);
    setMock.mockResolvedValue({ ...PLAIN, can_adjudicate: true });
    render(<Users />);
    await screen.findByText("Bob Reviewer");
    fireEvent.click(within(rowByText("Bob Reviewer")).getByRole("button", { name: "Grant" }));

    const dialog = await screen.findByRole("dialog", { name: "Grant adjudication" });
    fireEvent.change(within(dialog).getByLabelText("Audit note"), {
      target: { value: "grant note" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Grant" }));

    // Modal closes; the row now reflects the returned (granted) row.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const bobRow = rowByText("Bob Reviewer");
    expect(within(bobRow).getByText("Can adjudicate")).toBeTruthy();
    expect(within(bobRow).getByRole("button", { name: "Revoke" })).toBeTruthy();
    expect(screen.getByText(/Granted tension adjudication to Bob Reviewer\./)).toBeTruthy();
    expect(screen.getByText(/Recorded in the audit log/)).toBeTruthy();
  });

  it("revoke calls setUserAdjudicate(id, false, note) and reflects the revoked row", async () => {
    listMock.mockResolvedValue([ADMIN]);
    setMock.mockResolvedValue({ ...ADMIN, can_adjudicate: false });
    render(<Users />);
    await screen.findByText("Alice Admin");
    fireEvent.click(within(rowByText("Alice Admin")).getByRole("button", { name: "Revoke" }));

    const dialog = await screen.findByRole("dialog", { name: "Revoke adjudication" });
    fireEvent.change(within(dialog).getByLabelText("Audit note"), {
      target: { value: "stepping down from review duty" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Revoke" }));

    await waitFor(() =>
      expect(setMock).toHaveBeenCalledWith("u-admin", false, "stepping down from review duty"),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const row = rowByText("Alice Admin");
    expect(within(row).getByText("Not granted")).toBeTruthy();
    expect(within(row).getByRole("button", { name: "Grant" })).toBeTruthy();
    expect(screen.getByText(/Revoked tension adjudication from Alice Admin\./)).toBeTruthy();
  });

  it("surfaces a server error inside the dialog without closing it", async () => {
    listMock.mockResolvedValue([PLAIN]);
    setMock.mockRejectedValue(new ApiError(409, "user is mid-migration"));
    render(<Users />);
    await screen.findByText("Bob Reviewer");
    fireEvent.click(within(rowByText("Bob Reviewer")).getByRole("button", { name: "Grant" }));

    const dialog = await screen.findByRole("dialog", { name: "Grant adjudication" });
    fireEvent.change(within(dialog).getByLabelText("Audit note"), {
      target: { value: "grant note" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Grant" }));

    expect(await within(dialog).findByText(/user is mid-migration/)).toBeTruthy();
    expect(screen.getByRole("dialog", { name: "Grant adjudication" })).toBeTruthy();
    expect(setMock).toHaveBeenCalledTimes(1);
  });
});
