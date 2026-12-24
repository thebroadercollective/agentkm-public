import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { Disagreement } from "../../api/types";
import { Disagreements } from "./Disagreements";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, listDisagreements: vi.fn(), settleDisagreement: vi.fn() };
});
import { listDisagreements, settleDisagreement } from "../../api/client";

const listMock = vi.mocked(listDisagreements);
const settleMock = vi.mocked(settleDisagreement);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function row(over: Partial<Disagreement> = {}): Disagreement {
  return {
    verdict_id: "v-1",
    item_id: "ri-1",
    entity_a: { id: "e-1", name: "Rosatom" },
    entity_b: { id: "e-2", name: "Росатом" },
    machine_decision: {
      campaign: "relight-2026-08-23",
      actor: "system:llm-adjudication:relight-2026-08-23",
      decided_at: "2026-08-23T12:00:00Z",
      effect: "merged",
      audit_ids: [4711, 4712],
    },
    human_decision: {
      actor: "admin",
      decided_at: "2026-08-20T09:00:00Z",
      action: "upheld_merge",
      audit_ids: [3001],
    },
    qa: { sitter: "admin", ts: "2026-08-24T08:00:00Z" },
    settled: false,
    ...over,
  };
}

describe("Disagreements tab", () => {
  it("labels a lifted (Han) sitting's row by its scope, never as en/ru (OI-461)", async () => {
    listMock.mockResolvedValue({
      items: [
        row({
          scope: {
            pair_script: "han",
            config_sha: "eae06ae2d6b5",
            label: "han@eae06ae2d6b5",
            certified_scope: false,
          },
        }),
      ],
    });
    render(<Disagreements />);
    await screen.findByText("Rosatom");
    expect(screen.getByText("han@eae06ae2d6b5")).toBeTruthy();
    expect(screen.getByText("Scope")).toBeTruthy();
  });

  it("lists open items and hides settled ones by default", async () => {
    listMock.mockResolvedValue({ items: [row()] });
    render(<Disagreements />);

    await screen.findByText("Rosatom");
    expect(listMock).toHaveBeenCalledWith(false);
    expect(screen.getByText("open")).toBeTruthy();
  });

  it("re-requests with include_settled when the toggle is turned on (filter, not delete)", async () => {
    listMock.mockResolvedValue({ items: [row()] });
    render(<Disagreements />);
    await screen.findByText("Rosatom");

    listMock.mockResolvedValue({ items: [row(), row({ verdict_id: "v-2", settled: true })] });
    fireEvent.click(screen.getByLabelText("Show settled"));

    await waitFor(() => expect(listMock).toHaveBeenLastCalledWith(true));
    await screen.findByText("settled");
  });

  it("opens a detail with both decisions side by side, actors, timestamps and audit ids", async () => {
    listMock.mockResolvedValue({ items: [row()] });
    render(<Disagreements />);
    fireEvent.click(await screen.findByText("Rosatom"));

    const detail = await screen.findByTestId("disagreement-detail");
    const machine = within(detail).getByTestId("machine-decision");
    const human = within(detail).getByTestId("human-decision");

    expect(within(machine).getByText("system:llm-adjudication:relight-2026-08-23")).toBeTruthy();
    expect(within(machine).getByText("2026-08-23T12:00:00Z")).toBeTruthy();
    expect(within(machine).getByText("4711, 4712")).toBeTruthy();

    expect(within(human).getByText("upheld_merge")).toBeTruthy();
    expect(within(human).getByText("2026-08-20T09:00:00Z")).toBeTruthy();
    expect(within(human).getByText("3001")).toBeTruthy();
  });

  it("shows the unmerge as a documented command against the MACHINE audit id, not a button", async () => {
    listMock.mockResolvedValue({ items: [row()] });
    render(<Disagreements />);
    fireEvent.click(await screen.findByText("Rosatom"));

    const detail = await screen.findByTestId("disagreement-detail");
    expect(within(detail).getByTestId("copy-command").textContent).toBe(
      "km entities unmerge --audit-id 4711 --actor <your-username>",
    );
    // The only buttons in the detail are Copy and the audit-marker "Mark settled".
    const names = within(detail)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label") ?? b.textContent);
    expect(names).toEqual([
      "Copy command: km entities unmerge --audit-id 4711 --actor <your-username>",
      "Mark settled",
    ]);
  });

  it("says the settle POST writes an audit marker only", async () => {
    listMock.mockResolvedValue({ items: [row()] });
    render(<Disagreements />);
    fireEvent.click(await screen.findByText("Rosatom"));
    const detail = await screen.findByTestId("disagreement-detail");
    expect(detail.textContent).toContain("This writes an audit marker only");
    expect(detail.textContent).toContain("qa.disagreement_settled");
  });

  it("settles with the note and refetches", async () => {
    listMock.mockResolvedValue({ items: [row()] });
    settleMock.mockResolvedValue({});
    render(<Disagreements />);
    fireEvent.click(await screen.findByText("Rosatom"));
    await screen.findByTestId("disagreement-detail");

    fireEvent.change(screen.getByLabelText("Note (recorded in the audit row)"), {
      target: { value: "unmerged 4711" },
    });
    listMock.mockResolvedValue({ items: [] });
    fireEvent.click(screen.getByRole("button", { name: "Mark settled" }));

    await waitFor(() => expect(settleMock).toHaveBeenCalledWith("v-1", "unmerged 4711"));
    await screen.findByTestId("no-disagreements");
    expect(listMock).toHaveBeenCalledTimes(2);
  });

  it("keeps the row and shows the error when the settle POST fails", async () => {
    listMock.mockResolvedValue({ items: [row()] });
    settleMock.mockRejectedValue(new Error("audit write failed"));
    render(<Disagreements />);
    fireEvent.click(await screen.findByText("Rosatom"));
    await screen.findByTestId("disagreement-detail");

    fireEvent.click(screen.getByRole("button", { name: "Mark settled" }));
    await screen.findByText("audit write failed");
    expect(screen.getByTestId("disagreement-detail")).toBeTruthy();
  });

  it("shows an empty state when nothing is open", async () => {
    listMock.mockResolvedValue({ items: [] });
    render(<Disagreements />);
    const empty = await screen.findByTestId("no-disagreements");
    expect(within(empty).getByText("No disagreements")).toBeTruthy();
    expect(empty.textContent).toMatch(/Settled items are hidden/);
  });

  it("self-gates a 403", async () => {
    listMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Disagreements />);
    await screen.findByText("Admin role required");
  });
});
