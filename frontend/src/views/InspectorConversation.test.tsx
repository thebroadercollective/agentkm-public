// Session 141 lane UIWIRE (DESIGN §10): the Inspector's conversation-turn panel reads `turn_context` as GET
// /traces/{id} returns it — known sections render what is present, unknown keys are kept under "Other recorded
// fields", a missing or malformed record never breaks the page, and a single-shot trace shows nothing new.
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/endpoints", () => ({ getConversation: vi.fn() }));

import * as endpoints from "../api/endpoints";
import type { ConversationDetail, TraceRow } from "../api/types";
import { ConversationTurnPanel, type ConversationTraceRow } from "./InspectorConversation";

const ep = vi.mocked(endpoints);

const base: TraceRow = {
  trace_id: "t-1",
  user_id: "u1",
  query: "pump seal interval",
  router: {} as TraceRow["router"],
  stages: {} as TraceRow["stages"],
  selected: [],
  answer_id: "a-1",
};

const CONV: ConversationDetail = {
  conversation: {
    conversation_id: "c-1",
    title: "Pump",
    answer_language: null,
    starred: false,
    archived: false,
    created_at: "x",
    updated_at: "x",
  },
  kb_changed: false,
  sources: [],
  turns: [0, 1, 2].map((i) => ({
    trace_id: `t-${i}`,
    turn_index: i,
    attempt: i === 1 ? 2 : 1,
    turn_kind: (["initial", "drilldown", "consolidated"] as const)[i],
    user_text: `Q${i}`,
    standalone_query: null,
    interpretation: null,
    finished_at: "x",
    turn_error: null,
    interrupted: false,
    answer: null,
    attempts: i === 1 ? 2 : 1,
  })),
};

function show(trace: ConversationTraceRow) {
  return render(
    <MemoryRouter>
      <ConversationTurnPanel trace={trace} />
    </MemoryRouter>,
  );
}

// Braces: a function returned from beforeEach is run as its teardown (the mock itself would be called after the test).
beforeEach(() => {
  ep.getConversation.mockResolvedValue(CONV);
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("ConversationTurnPanel", () => {
  it("a single-shot trace (no conversation) renders nothing and reads nothing", () => {
    for (const conversation_id of [undefined, null]) {
      const { container } = show({ ...base, conversation_id });
      expect(container.textContent).toBe("");
      cleanup();
    }
    expect(ep.getConversation).not.toHaveBeenCalled();
  });

  it("renders the reading, history used, carried vs fresh, budget, degradations and the conversation", async () => {
    show({
      ...base,
      conversation_id: "c-1",
      turn_index: 1,
      turn_kind: "drilldown",
      attempt: 2,
      user_text: "and the seals [1]?",
      turn_context: {
        interpretation: {
          kind: "drilldown",
          standalone_query: "pump P-1 seal replacement interval",
          focus_cites: [1, 4],
          focus_turn: 0,
          correction: false,
          degraded: true,
          call: { model: "km-generate", prompt_sha: "abc", latency_ms: 812 },
        },
        history: {
          decisions: [
            { turn_index: 0, treatment: "focus", est_tokens: 410 },
            { turn_index: 1, treatment: "question_only", est_tokens: 12 },
            { turn_index: 2, treatment: "dropped", est_tokens: 0 },
          ],
          cap: 6000,
          est_tokens_after: 422,
        },
        carried: { asked: [1, 4], delivered: [1], missing: [4] },
        fresh: [5, 6],
        budget: { input_budget: 50000, question_tokens: 30, fresh_kept: 2 },
        degradations: [{ class: "conversation.carried_source_missing", missing: [4] }],
        new_key_from_turn: { nested: { deep: 1 } },
      },
    });
    const panel = screen.getByRole("region", { name: "Conversation turn" });
    expect(panel.textContent).toContain("Turn 2 · Drill-down · attempt 2");
    const link = within(panel).getByRole("link", { name: "Open the conversation" });
    expect(link.getAttribute("href")).toBe("/ask/c/c-1#t1");
    expect(within(panel).getByRole("region", { name: "User text" }).textContent).toContain(
      "and the seals [1]?",
    );

    const reading = within(panel).getByRole("region", { name: "Reading" });
    expect(reading.textContent).toContain("Searched forpump P-1 seal replacement interval");
    expect(reading.textContent).toContain("Focus sources[1], [4]");
    expect(reading.textContent).toContain("Focus turnTurn 1");
    expect(reading.textContent).toContain("yes — read as a new question");
    expect(reading.textContent).toContain("Latency ms812"); // the call record, generically

    const hist = within(panel).getByRole("region", { name: "History used" });
    const rows = within(hist)
      .getAllByRole("row")
      .slice(1)
      .map((r) => r.textContent);
    expect(rows).toEqual([
      "Turn 1verbatim (focus turn)410",
      "Turn 2question only12",
      "Turn 3dropped0",
    ]);
    expect(hist.textContent).toContain("Cap6,000");
    expect(hist.textContent).not.toContain("Decisions"); // not repeated as a raw field

    const src = within(panel).getByRole("region", { name: "Carried vs fresh sources" });
    expect(src.textContent).toContain("Carried · asked[1], [4]");
    expect(src.textContent).toContain("Carried · missing[4] no longer available");
    expect(src.textContent).toContain("Fresh (this turn's search)[5], [6]");

    const budget = within(panel).getByRole("region", { name: "Budget split" });
    expect(budget.textContent).toContain("Input budget50,000");
    expect(within(panel).getByRole("region", { name: "Degradations" }).textContent).toContain(
      "conversation.carried_source_missing",
    );
    // A key no section knows is kept, never dropped.
    const other = within(panel).getByRole("region", { name: "Other recorded fields" });
    expect(other.textContent).toContain("New key from turn");
    expect(other.textContent).toContain("Deep1");

    // The conversation's turns: links to the others, this one marked.
    const list = await within(panel).findByRole("list", { name: "Turns of this conversation" });
    expect(ep.getConversation).toHaveBeenCalledWith("c-1");
    const items = within(list).getAllByRole("listitem");
    expect(items.map((i) => i.textContent)).toEqual([
      "Turn 1 · Question",
      "Turn 2 · Drill-down (this trace) · attempt 2 of 2",
      "Turn 3 · Consolidated answer",
    ]);
    expect(within(items[0]).getByRole("link").getAttribute("href")).toBe("/inspector/t-0");
    expect(within(items[1]).queryByRole("link")).toBeNull();
  });

  it("no turn_context: says so; malformed values and odd shapes never break the panel", async () => {
    show({ ...base, conversation_id: "c-1", turn_index: 0 });
    const panel = screen.getByRole("region", { name: "Conversation turn" });
    expect(panel.textContent).toContain("No turn record was stored for this trace");
    // The user text falls back to the trace's query.
    expect(within(panel).getByRole("region", { name: "User text" }).textContent).toContain(
      "pump seal interval",
    );
    cleanup();
    show({
      ...base,
      conversation_id: "c-1",
      turn_index: 3,
      turn_context: {
        interpretation: "not an object",
        history: [{ turn_index: 0, treatment: "verbatim", est_tokens: 5 }],
        carried: 3,
        fresh_numbers: [],
        budget_split: 17,
        warnings: ["conversation.history_trimmed"],
      },
    });
    const p2 = screen.getByRole("region", { name: "Conversation turn" });
    expect(within(p2).queryByRole("region", { name: "Reading" })).toBeNull();
    expect(within(p2).getByRole("region", { name: "History used" }).textContent).toContain(
      "Turn 1verbatim5",
    );
    const src = within(p2).getByRole("region", { name: "Carried vs fresh sources" });
    expect(src.textContent).toContain("Carried3");
    expect(src.textContent).toContain("none");
    expect(within(p2).getByRole("region", { name: "Budget split" }).textContent).toContain("17");
    expect(within(p2).getByRole("region", { name: "Degradations" }).textContent).toContain(
      "conversation.history_trimmed",
    );
    await waitFor(() => expect(ep.getConversation).toHaveBeenCalled());
  });

  it("a consolidated turn shows its counts-only consolidation pointer (rehearsal F8, DESIGN §6.7 Rev 2.4)", async () => {
    show({
      ...base,
      conversation_id: "c-1",
      turn_index: 2,
      turn_kind: "consolidated",
      user_text: "",
      turn_context: {
        kind: "consolidated",
        delivered: [1, 2],
        fresh: [],
        warnings: [],
        consolidation: {
          path: "outline",
          sections: 4,
          calls: 5,
          record: "answers.post_check.consolidation",
        },
      },
    });
    const panel = screen.getByRole("region", { name: "Conversation turn" });
    const sec = within(panel).getByRole("region", { name: "Consolidation" });
    expect(sec.textContent).toContain("Outline, then sections");
    expect(sec.textContent).toContain("Sections4");
    expect(sec.textContent).toContain("Model calls5");
    expect(sec.textContent).toContain("answers.post_check.consolidation");
    // claimed by its own section: not repeated under "Other recorded fields"
    const other = within(panel).queryByRole("region", { name: "Other recorded fields" });
    expect(other?.textContent ?? "").not.toContain("Model calls");
    expect(other?.textContent ?? "").not.toContain("answers.post_check.consolidation");
    await waitFor(() => expect(ep.getConversation).toHaveBeenCalled());
    cleanup();
    // a malformed pointer never breaks the panel
    show({ ...base, conversation_id: "c-1", turn_index: 2, turn_context: { consolidation: 7 } });
    expect(
      within(screen.getByRole("region", { name: "Consolidation" })).getByText("7"),
    ).toBeTruthy();
  });

  it("the conversation cannot be listed (another user's, pruned): says so, the rest still renders", async () => {
    ep.getConversation.mockRejectedValue(new Error("not found"));
    show({ ...base, conversation_id: "c-1", turn_index: 0, turn_context: {} });
    expect(
      await screen.findByText("The conversation's turns could not be listed: not found"),
    ).toBeTruthy();
    expect(screen.getByRole("region", { name: "User text" })).toBeTruthy();
  });
});
