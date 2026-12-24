import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import type { EndpointRow, EndpointsView } from "../../api/servedEndpoints";
import {
  Endpoints,
  byWhom,
  draftOf,
  draftProblem,
  modelWarnings,
  planOf,
  rebase,
} from "./Endpoints";

vi.mock("../../api/servedEndpoints", () => ({
  getEndpoints: vi.fn(),
  getEndpointHistory: vi.fn(),
  stateEndpointModel: vi.fn(),
  stateEndpointCap: vi.fn(),
}));
import {
  getEndpointHistory,
  getEndpoints,
  stateEndpointCap,
  stateEndpointModel,
} from "../../api/servedEndpoints";

const getMock = vi.mocked(getEndpoints);
const historyMock = vi.mocked(getEndpointHistory);
const modelMock = vi.mocked(stateEndpointModel);
const capMock = vi.mocked(stateEndpointCap);

const EXTRACT: EndpointRow = {
  endpoint: "km-extract-1",
  purpose: "Reads documents",
  active: true,
  phases: ["loading documents"],
  model: {
    model: "Maker/M-A",
    read_not_stated: null,
    served_name: "km-extract-1",
    max_model_len: 98304,
    prefix_caching: null,
    reasoning_default: null,
    at: "2026-12-20T11:49:40Z",
    by: "cli:ai",
    source: "said so",
  },
  cap: {
    rule: "stated",
    fixed: 48,
    stated: 32,
    at: "2026-12-22T02:32:27Z",
    by: "anna",
    source: "said so",
    running: 32,
    reload_needed: false,
    restate: false,
    consequence: "The new number counts after the dispatcher reads the record again.",
  },
  effects: [{ tone: "warn", text: "Certified with another model." }],
  approvals: [{ what: "merge", model: "Maker/M-A", languages: ["English", "Russian"] }],
  external: false,
  model_consequence: ["Nothing needs a restart.", "Decisions made after this carry the new model."],
  reload_command: "km dispatch reload --expect-alias km-extract-1",
  host_check: { allowed: false, how: null },
};

const RERANK: EndpointRow = {
  ...EXTRACT,
  endpoint: "km-rerank",
  purpose: "Orders search results",
  active: false,
  phases: ["answering questions"],
  model: {
    model: null,
    read_not_stated: null,
    served_name: null,
    max_model_len: null,
    prefix_caching: null,
    reasoning_default: null,
    at: null,
    by: null,
    source: null,
  },
  cap: {
    ...EXTRACT.cap,
    rule: "fixed",
    fixed: 8,
    stated: null,
    at: null,
    by: null,
    source: null,
    running: null,
    consequence: "Fixed at 8 in km.toml.",
  },
  effects: [{ tone: "blocked", text: "The reranker refuses to run." }],
  approvals: [],
  reload_command: "km dispatch reload --expect-alias km-rerank",
};

function viewOf(...endpoints: EndpointRow[]): EndpointsView {
  return {
    phase: "loading documents",
    model_record: { state: "ok", fault: null },
    cap_record: { state: "ok", fault: null },
    dispatcher_read: true,
    cap_limit: 64,
    host_checks_allowed: false,
    endpoints,
  };
}

beforeEach(() => {
  getMock.mockResolvedValue(viewOf(EXTRACT, RERANK));
});

afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});

async function openForm(button: string) {
  render(<Endpoints />);
  fireEvent.click(await screen.findByRole("button", { name: button }));
  return within(screen.getByRole("dialog"));
}

const type = (el: HTMLElement, value: string) => fireEvent.change(el, { target: { value } });

describe("the form's rules", () => {
  it("writes only the record that changed, and the model again when nothing did", () => {
    const d = draftOf(EXTRACT);
    expect(planOf(EXTRACT, d)).toEqual({ model: true, cap: false, same: true });
    expect(planOf(EXTRACT, { ...d, cap: "24" })).toEqual({ model: false, cap: true, same: false });
    expect(planOf(EXTRACT, { ...d, window: "65536" })).toMatchObject({ model: true, cap: false });
  });

  it("names the first thing that is wrong", () => {
    const d = { ...draftOf(EXTRACT), source: "me" };
    expect(draftProblem(EXTRACT, d, 64)).toBeNull();
    expect(draftProblem(EXTRACT, { ...d, source: " " }, 64)).toMatch(/where this statement comes/);
    expect(draftProblem(EXTRACT, { ...d, model: "" }, 64)).toMatch(/Name the model/);
    expect(draftProblem(EXTRACT, { ...d, model: "a b" }, 64)).toMatch(/no spaces/);
    expect(draftProblem(EXTRACT, { ...d, window: "98k" }, 64)).toMatch(/whole number of tokens/);
    expect(draftProblem(EXTRACT, { ...d, cap: "" }, 64)).toMatch(/cannot be taken back/);
    expect(draftProblem(EXTRACT, { ...d, cap: "0" }, 64)).toMatch(/above 0/);
    expect(draftProblem(EXTRACT, { ...d, cap: "160" }, 64)).toMatch(/ruling/);
    expect(draftProblem(EXTRACT, { ...d, cap: "160", ruling: "R-1-2" }, 64)).toBeNull();
    expect(draftProblem(RERANK, { ...draftOf(RERANK), source: "me" }, 64)).toMatch(/Nothing is/);
  });

  it("says before the click what another model stops, and what the approved one brings back", () => {
    expect(modelWarnings(EXTRACT, "Maker/M-A")).toEqual([]);
    expect(modelWarnings(EXTRACT, " ")).toEqual([]);
    expect(modelWarnings(EXTRACT, "Maker/M-B")).toEqual([
      "Merging of names stops in 2 language groups until it is approved for the new model. " +
        "Stating Maker/M-A again brings it back. Pairs already answered are asked again.",
    ]);
    const other = { ...EXTRACT, model: { ...EXTRACT.model, model: "Maker/M-B" } };
    expect(modelWarnings(other, "Maker/M-A")).toEqual([
      "Merging of names starts again in 2 language groups.",
    ]);
    // nothing had stopped for an endpoint that is not in use now
    expect(modelWarnings({ ...other, active: false }, "Maker/M-A")).toEqual([
      "Merging of names goes on in 2 language groups with this model.",
    ]);
    expect(modelWarnings(other, "Maker/M-C")[0]).toMatch(/approved there for Maker\/M-A/);
    expect(modelWarnings({ ...EXTRACT, approvals: null }, "Maker/M-B")[0]).toMatch(
      /could not be read/,
    );
    const conflicts: EndpointRow = {
      ...EXTRACT,
      approvals: [{ what: "conflicts", model: "Maker/M-A", languages: ["English"] }],
    };
    expect(modelWarnings(conflicts, "Maker/M-B")[0]).toMatch(
      /^Judging of conflicting facts stops in 1 language group until/,
    );
  });

  it("keeps what was typed and takes the new record for the rest", () => {
    const was = draftOf(EXTRACT);
    const now = {
      ...was,
      model: "Maker/Theirs",
      window: "65536",
      caching: "on" as const,
      cap: "16",
    };
    expect(rebase({ ...was, cap: "24", source: "me" }, was, now)).toEqual({
      ...now,
      cap: "24",
      source: "me",
    });
  });

  it("says who stated it", () => {
    expect(byWhom("cli:ai")).toBe("ai (command line)");
    expect(byWhom("anna")).toBe("anna");
  });
});

describe("the page", () => {
  it("lists the endpoints in use and the others, with what is not stated and what that stops", async () => {
    render(<Endpoints />);
    const now = within(await screen.findByRole("table", { name: "Endpoints in use now" }));
    expect(now.getByText("Maker/M-A")).toBeTruthy();
    expect(now.getByText(/ai \(command line\)/)).toBeTruthy();
    expect(now.getByText("Context window: 98,304 tokens")).toBeTruthy();
    const later = within(screen.getByRole("table", { name: "Endpoints not in use now" }));
    expect(later.getByText("Not stated")).toBeTruthy();
    expect(
      later.getByText("Not stated: context window, prefix caching, reasoning by default"),
    ).toBeTruthy();
    expect(later.getByText("Stopped")).toBeTruthy();
    expect(later.getByText(/reranker refuses/)).toBeTruthy();
    expect(later.getByText(/8 \(set in km.toml\)/)).toBeTruthy();
  });

  it("shows the host-check permission read-only, with how to change it", async () => {
    render(<Endpoints />);
    const box = within(await screen.findByRole("region", { name: /ask a host directly/ }));
    expect(box.getByText("No.")).toBeTruthy();
    expect(box.getByText(/engine_reads = "allowed"/)).toBeTruthy();
    expect(box.queryByRole("button")).toBeNull();
    cleanup();
    getMock.mockResolvedValue({
      ...viewOf({ ...EXTRACT, host_check: { allowed: true, how: "its model list" } }),
      host_checks_allowed: true,
    });
    render(<Endpoints />);
    expect(await screen.findByText(/Yes, for these endpoints only/)).toBeTruthy();
    expect(screen.getByText(/its model list/)).toBeTruthy();
  });

  it("shows the command when the dispatcher still uses the old number", async () => {
    getMock.mockResolvedValue(
      viewOf({ ...EXTRACT, cap: { ...EXTRACT.cap, running: 48, reload_needed: true } }),
    );
    render(<Endpoints />);
    expect(await screen.findByText(/still uses 48/)).toBeTruthy();
    expect(screen.getByTestId("copy-command").textContent).toBe(EXTRACT.reload_command);
  });

  it("says so when a record or the dispatcher cannot be read", async () => {
    getMock.mockResolvedValue({
      ...viewOf(EXTRACT),
      dispatcher_read: false,
      model_record: { state: "malformed", fault: "not JSON" },
    });
    render(<Endpoints />);
    expect(await screen.findByText(/every model counts as not stated/)).toBeTruthy();
    expect(screen.getByText(/dispatcher did not answer/)).toBeTruthy();
  });

  it("gates itself on 403 and offers a retry on any other failure", async () => {
    getMock.mockRejectedValueOnce(new ApiError(403, "admin role required"));
    render(<Endpoints />);
    expect(await screen.findByText("Admin role required")).toBeTruthy();
    cleanup();
    getMock.mockRejectedValueOnce(new ApiError(500, "boom"));
    render(<Endpoints />);
    fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Maker/M-A")).toBeTruthy();
  });
});

describe("a statement", () => {
  it("says what it does, sends the model, then the parallel requests again for the new model", async () => {
    const moved: EndpointRow = {
      ...EXTRACT,
      model: { ...EXTRACT.model, model: "Maker/M-B", at: "2026-12-22T10:00:00Z" },
      cap: { ...EXTRACT.cap, restate: true },
    };
    modelMock.mockResolvedValue({ audit_id: 1, view: viewOf(moved, RERANK) });
    capMock.mockResolvedValue({
      audit_id: 2,
      view: viewOf({ ...moved, cap: { ...moved.cap, restate: false } }, RERANK),
    });
    const form = await openForm("Change km-extract-1");
    type(form.getByLabelText(/^Model/), " Maker/M-B ");
    fireEvent.change(form.getByLabelText("Prefix caching"), { target: { value: "on" } });
    const note = within(form.getByRole("note"));
    expect(note.getByText("Decisions made after this carry the new model.")).toBeTruthy();
    expect(note.getByText(/stated again for this one/)).toBeTruthy();
    expect(note.getByText(/engine itself is not contacted/)).toBeTruthy();
    expect(note.getByText(/Merging of names stops in 2 language groups/)).toBeTruthy();
    // the box follows the model field, before every other one
    const box = form.getByRole("note");
    const field = form.getByLabelText("Model");
    const after = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(field.compareDocumentPosition(box) & after).toBeTruthy();
    expect(
      box.compareDocumentPosition(form.getByLabelText("Parallel requests")) & after,
    ).toBeTruthy();
    expect(field.getAttribute("aria-describedby")).toBeTruthy();

    fireEvent.click(form.getByRole("button", { name: "Record" }));
    expect(form.getByRole("alert").textContent).toMatch(/where this statement comes from/);
    expect(modelMock).not.toHaveBeenCalled();

    type(form.getByLabelText(/Where this comes from/), "re-served today");
    fireEvent.click(form.getByRole("button", { name: "Record" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(modelMock).toHaveBeenCalledWith("km-extract-1", {
      model: "Maker/M-B",
      served_name: "km-extract-1",
      max_model_len: 98304,
      prefix_caching: true,
      reasoning_default: null,
      source: "re-served today",
      seen_at: EXTRACT.model.at,
    });
    expect(capMock).toHaveBeenCalledWith("km-extract-1", {
      max_num_seqs: 32,
      ruling: null,
      source: "re-served today",
      seen_at: EXTRACT.cap.at,
      seen_model_at: moved.model.at,
    });
    expect(screen.getByText(/Recorded for km-extract-1/)).toBeTruthy();
    expect(screen.getByText(EXTRACT.reload_command)).toBeTruthy();
  });

  it("sends only the parallel requests when only they changed", async () => {
    capMock.mockResolvedValue({ audit_id: 2, view: viewOf(EXTRACT, RERANK) });
    const form = await openForm("Change km-extract-1");
    type(form.getByLabelText(/^Parallel requests/), "24");
    type(form.getByLabelText(/Where this comes from/), "me");
    fireEvent.click(form.getByRole("button", { name: "Record" }));
    await waitFor(() => expect(capMock).toHaveBeenCalledTimes(1));
    expect(modelMock).not.toHaveBeenCalled();
  });

  it("has no field for a number km.toml fixes, and no command for an endpoint not in use", async () => {
    const stated = { ...RERANK, model: { ...RERANK.model, model: "Maker/R", at: "x" } };
    modelMock.mockResolvedValue({ audit_id: 3, view: viewOf(EXTRACT, stated) });
    const form = await openForm("State km-rerank");
    expect(form.queryByLabelText(/^Parallel requests/)).toBeNull();
    type(form.getByLabelText(/^Model/), "Maker/R");
    type(form.getByLabelText(/Where this comes from/), "me");
    fireEvent.click(form.getByRole("button", { name: "Record" }));
    expect(await screen.findByText(/Recorded for km-rerank/)).toBeTruthy();
    expect(modelMock.mock.calls[0][1].seen_at).toBeNull();
    expect(capMock).not.toHaveBeenCalled();
    expect(screen.queryByTestId("copy-command")).toBeNull();
  });

  it("keeps the form open on a refusal, says what was recorded, and sends the rest only", async () => {
    const moved: EndpointRow = {
      ...EXTRACT,
      model: { ...EXTRACT.model, model: "Maker/M-B", at: "2026-12-22T10:00:00Z" },
      cap: { ...EXTRACT.cap, restate: true },
    };
    modelMock.mockResolvedValue({ audit_id: 1, view: viewOf(moved) });
    capMock.mockRejectedValueOnce(new ApiError(500, "disk full"));
    capMock.mockResolvedValueOnce({ audit_id: 2, view: viewOf(EXTRACT) });
    const form = await openForm("Change km-extract-1");
    type(form.getByLabelText(/^Model/), "Maker/M-B");
    type(form.getByLabelText(/Where this comes from/), "me");
    fireEvent.click(form.getByRole("button", { name: "Record" }));
    const alert = await form.findByRole("alert");
    expect(alert.textContent).toMatch(/The model was recorded, but the parallel requests were not/);
    expect(alert.textContent).toMatch(/disk full/);
    fireEvent.click(form.getByRole("button", { name: "Record" }));
    await waitFor(() => expect(capMock).toHaveBeenCalledTimes(2));
    expect(modelMock).toHaveBeenCalledTimes(1);
  });

  it("reads the page again when somebody else stated it meanwhile", async () => {
    modelMock.mockRejectedValueOnce(new ApiError(409, "Somebody stated this endpoint again"));
    const form = await openForm("Change km-extract-1");
    const theirs = {
      ...EXTRACT,
      model: {
        ...EXTRACT.model,
        model: "Maker/Theirs",
        max_model_len: 65536,
        at: "2026-12-22T11:00:00Z",
      },
    };
    getMock.mockResolvedValue(viewOf(theirs, RERANK));
    type(form.getByLabelText(/^Model/), "Maker/M-B");
    type(form.getByLabelText(/Where this comes from/), "me");
    fireEvent.click(form.getByRole("button", { name: "Record" }));
    expect(await form.findByText(/Recorded now: Maker\/Theirs/)).toBeTruthy();
    expect(form.getByRole("alert").textContent).toMatch(/Somebody stated/);
    expect((form.getByLabelText(/^Model/) as HTMLInputElement).value).toBe("Maker/M-B");
    // a field nobody touched takes their value, so recording does not undo it
    expect((form.getByLabelText(/^Context window/) as HTMLInputElement).value).toBe("65536");
    modelMock.mockResolvedValue({ audit_id: 1, view: viewOf(theirs, RERANK) });
    fireEvent.click(form.getByRole("button", { name: "Record" }));
    await waitFor(() => expect(modelMock).toHaveBeenCalledTimes(2));
    expect(modelMock.mock.calls[1][1].seen_at).toBe("2026-12-22T11:00:00Z");
  });
});

it("asks for an outside service's model by its route name", async () => {
  getMock.mockResolvedValue(viewOf({ ...RERANK, endpoint: "km-verify", external: true }));
  const form = await openForm("State km-verify");
  expect(form.getByText(/name in the gateway's route/)).toBeTruthy();
});

describe("the history", () => {
  it("lists earlier statements of both kinds", async () => {
    historyMock.mockResolvedValue([
      {
        audit_id: 9,
        at: "2026-12-22T02:32:27Z",
        by: "cli:ai",
        kind: "cap",
        old: { parallel_requests: 64 },
        new: { parallel_requests: 32 },
        source: "back to normal",
      },
      {
        audit_id: 8,
        at: "2026-12-20T11:49:40Z",
        by: "anna",
        kind: "model",
        old: null,
        new: { model: "Maker/M-A", max_model_len: 98304, prefix_caching: true },
        source: null,
      },
    ]);
    render(<Endpoints />);
    fireEvent.click(await screen.findByRole("button", { name: "History of km-extract-1" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(await dialog.findByText(/32 parallel requests/)).toBeTruthy();
    expect(dialog.getByText(/before: 64 parallel requests/)).toBeTruthy();
    expect(dialog.getByText("back to normal")).toBeTruthy();
    expect(dialog.getByText(/window 98,304 tokens, prefix caching on/)).toBeTruthy();
  });
});
