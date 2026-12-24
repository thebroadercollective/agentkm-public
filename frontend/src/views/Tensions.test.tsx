import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Tension, TensionDetail } from "../api/types";
import { Tensions } from "./Tensions";

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    api: vi.fn(),
    listTensions: vi.fn(),
    markTensionIrreconcilable: vi.fn(),
    resolveTension: vi.fn(),
    suppressTensionAttribute: vi.fn(),
  };
});
import {
  ApiError,
  api,
  listTensions,
  markTensionIrreconcilable,
  resolveTension,
  suppressTensionAttribute,
} from "../api/client";

const apiMock = vi.mocked(api);
const listTensionsMock = vi.mocked(listTensions);
const markIrreconcilableMock = vi.mocked(markTensionIrreconcilable);
const resolveTensionMock = vi.mocked(resolveTension);
const suppressAttributeMock = vi.mocked(suppressTensionAttribute);

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const TENSION: Tension = {
  tension_id: "t1",
  ttype: "hard",
  status: "open",
  dismissed_spurious: false,
  visibility: "admin",
  impact: 9.5,
  entity_ids: ["e1", "e2"],
  engine_rationale: "spec vs observation mismatch",
  needs_reeval: false,
  created_at: "2026-07-10T00:00:00Z",
};

const DETAIL: TensionDetail = {
  ...TENSION,
  poles: [
    {
      claim_id: "c1",
      quote: "pressure is 10 bar",
      value_raw: "10 bar",
      modality: "specification",
      polarity: "affirms",
      doc_id: "d1",
      doc_title: "spec.pdf",
      authority_tier: 1,
      advisory: false,
    },
  ],
};

const OK_RESULT = {
  tension_id: "t1",
  status: "acknowledged",
  dismissed_spurious: false,
  visibility: "admin",
};

/** Expand the row and wait for poles + the action bar to render. */
async function expandRow() {
  fireEvent.click(screen.getByRole("button", { name: "▸" }));
  await screen.findByText(/pressure is 10 bar/);
}

beforeEach(() => {
  apiMock.mockImplementation((path: string) => {
    if (path.startsWith("/admin/tensions/")) return Promise.resolve(DETAIL);
    return Promise.resolve(OK_RESULT);
  });
});

describe("Tensions view — states", () => {
  it("shows a spinner while the initial fetch is in flight", async () => {
    let resolveList: (rows: Tension[]) => void = () => {};
    listTensionsMock.mockReturnValue(new Promise((res) => (resolveList = res)));
    render(<Tensions />);
    expect(screen.getByRole("status", { name: /Loading tensions/i })).toBeTruthy();
    await act(async () => resolveList([]));
  });

  it("403 renders a reviewer-required message, not the table", async () => {
    listTensionsMock.mockRejectedValue(new ApiError(403, "forbidden"));
    render(<Tensions />);
    await screen.findByText(/Reviewer role required/);
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("error renders a retry action that re-fetches", async () => {
    listTensionsMock.mockRejectedValueOnce(new Error("network down"));
    render(<Tensions />);
    await screen.findByText(/Failed to load tensions/);
    expect(screen.getByText(/network down/)).toBeTruthy();

    listTensionsMock.mockResolvedValueOnce([TENSION]);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText(/spec vs observation mismatch/);
  });

  it("empty list shows the table's built-in empty state", async () => {
    listTensionsMock.mockResolvedValue([]);
    render(<Tensions />);
    await screen.findByText(/No tensions match/);
  });
});

describe("Tensions view — filters", () => {
  it("passes ttype/status/visibility/min_impact to listTensions", async () => {
    listTensionsMock.mockResolvedValue([TENSION]);
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    expect(listTensionsMock).toHaveBeenLastCalledWith({
      ttype: undefined,
      status: undefined,
      visibility: undefined,
      min_impact: undefined,
    });

    fireEvent.change(screen.getByLabelText("Type"), { target: { value: "hard" } });
    await waitFor(() =>
      expect(listTensionsMock).toHaveBeenLastCalledWith(expect.objectContaining({ ttype: "hard" })),
    );

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "open" } });
    await waitFor(() =>
      expect(listTensionsMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ status: "open" }),
      ),
    );

    fireEvent.change(screen.getByLabelText("Visibility"), { target: { value: "user" } });
    await waitFor(() =>
      expect(listTensionsMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ visibility: "user" }),
      ),
    );

    fireEvent.change(screen.getByLabelText("min impact"), { target: { value: "5" } });
    await waitFor(() =>
      expect(listTensionsMock).toHaveBeenLastCalledWith(expect.objectContaining({ min_impact: 5 })),
    );
  });

  it("Clear filters resets all four filters", async () => {
    listTensionsMock.mockResolvedValue([TENSION]);
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    fireEvent.change(screen.getByLabelText("Type"), { target: { value: "hard" } });
    await waitFor(() =>
      expect(listTensionsMock).toHaveBeenLastCalledWith(expect.objectContaining({ ttype: "hard" })),
    );
    fireEvent.click(screen.getByRole("button", { name: /Clear filters/i }));
    await waitFor(() =>
      expect(listTensionsMock).toHaveBeenLastCalledWith({
        ttype: undefined,
        status: undefined,
        visibility: undefined,
        min_impact: undefined,
      }),
    );
  });
});

describe("Tensions view — adjudication verbs", () => {
  beforeEach(() => {
    listTensionsMock.mockResolvedValue([TENSION]);
  });

  it("acknowledge calls POST /tensions/{id}/acknowledge and toasts success", async () => {
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.click(screen.getByRole("button", { name: /Acknowledge/ }));

    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        "/tensions/t1/acknowledge",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    await screen.findByText(/Acknowledge succeeded\./);
  });

  it("mark-irreconcilable calls the typed client wrapper", async () => {
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.click(screen.getByRole("button", { name: /Mark irreconcilable/ }));

    await waitFor(() => expect(markIrreconcilableMock).toHaveBeenCalledWith("t1"));
    await screen.findByText(/Mark irreconcilable succeeded\./);
  });

  it("dismiss-spurious calls POST /tensions/{id}/dismiss-spurious", async () => {
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.click(screen.getByRole("button", { name: /Dismiss as spurious/ }));

    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        "/tensions/t1/dismiss-spurious",
        expect.objectContaining({ method: "POST" }),
      ),
    );
    await screen.findByText(/Dismiss as spurious succeeded\./);
  });

  it("promote-visibility and demote-visibility call the matching POST routes", async () => {
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.click(screen.getByRole("button", { name: /Promote visibility/ }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        "/tensions/t1/promote-visibility",
        expect.objectContaining({ method: "POST" }),
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: /Demote visibility/ }));
    await waitFor(() =>
      expect(apiMock).toHaveBeenCalledWith(
        "/tensions/t1/demote-visibility",
        expect.objectContaining({ method: "POST" }),
      ),
    );
  });

  it("keyboard shortcuts invoke the same verbs as the buttons (e.g. `i` = mark-irreconcilable)", async () => {
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(markIrreconcilableMock).toHaveBeenCalledWith("t1"));
  });

  it("suppress-attribute surfaces the 409 ambiguous-attribute message from the backend", async () => {
    suppressAttributeMock.mockRejectedValue(
      new ApiError(
        409,
        "tension t1 has no single well-defined attribute across its 3 pole claim(s) (2 distinct attribute_id(s)) — cannot suppress; adjudicate the underlying claims/attribute directly",
      ),
    );
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.click(screen.getByRole("button", { name: /Suppress attribute/ }));

    await screen.findByText(/Cannot suppress attribute:.*no single well-defined attribute/);
  });

  it("resolve requires both rationale and citation before submitting", async () => {
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.click(screen.getByRole("button", { name: /Resolve…/ }));
    const dialog = await screen.findByRole("dialog", { name: "Resolve tension" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Resolve" }));

    expect(await within(dialog).findByText(/both required/)).toBeTruthy();
    expect(resolveTensionMock).not.toHaveBeenCalled();
  });

  it("with the Resolve modal open, background keyboard shortcuts fire NO audited verb", async () => {
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    // Open the Resolve modal (does not set busyId; resolve has its own busy state).
    fireEvent.click(screen.getByRole("button", { name: /Resolve…/ }));
    await screen.findByRole("dialog", { name: "Resolve tension" });

    // A single letter typed before focusing the textarea must NOT reach the
    // background AdjudicationActions bar and fire an audited state transition.
    fireEvent.keyDown(window, { key: "s" }); // suppress-attribute
    fireEvent.keyDown(window, { key: "i" }); // mark-irreconcilable
    fireEvent.keyDown(window, { key: "x" }); // dismiss-spurious

    expect(suppressAttributeMock).not.toHaveBeenCalled();
    expect(markIrreconcilableMock).not.toHaveBeenCalled();
    expect(apiMock).not.toHaveBeenCalledWith("/tensions/t1/dismiss-spurious", expect.anything());
  });

  it("resolve submits {rationale, citation} and closes the modal on success", async () => {
    resolveTensionMock.mockResolvedValue({
      tension_id: "t1",
      status: "resolved",
      dismissed_spurious: false,
      visibility: "admin",
    });
    render(<Tensions />);
    await screen.findByText(/spec vs observation mismatch/);
    await expandRow();

    fireEvent.click(screen.getByRole("button", { name: /Resolve…/ }));
    const dialog = await screen.findByRole("dialog", { name: "Resolve tension" });
    fireEvent.change(within(dialog).getByLabelText("Rationale"), {
      target: { value: "Spec supersedes the field observation." },
    });
    fireEvent.change(within(dialog).getByLabelText("Citation"), {
      target: { value: "GOST 12.2-2021 §4.3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Resolve" }));

    await waitFor(() =>
      expect(resolveTensionMock).toHaveBeenCalledWith("t1", {
        rationale: "Spec supersedes the field observation.",
        citation: "GOST 12.2-2021 §4.3",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    await screen.findByText(/Tension resolved\./);
  });
});
