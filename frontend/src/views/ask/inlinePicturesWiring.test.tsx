// Lane s147-inlinepics (owner R-147-23): the cited pictures travel from the wire to the screen on EVERY answer path —
// a live `final` frame (single-shot and conversation turn: both go through `turnFromFinal`), a stored trace re-opened
// in Ask (`turnFromTrace`), a stored single trace opened as a conversation (`convTurnFromTrace`), a stored conversation
// turn (`convTurnFromStored`) and the Inspector's answer panel. Each path is rendered to an <img> here, so dropping
// any one link of the chain (a builder that forgets `pictures`, a view that does not pass it) turns a test red.
import { cleanup, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  AnswerPicture,
  AskFinal,
  Citation,
  ConversationTurn,
  TraceAnswer,
  TraceRow,
} from "../../api/types";
import { AnswerPanel } from "../../components/inspector/AnswerPanel";
import { fixtureSynthTrace } from "../../components/inspector/inspector.fixture";
import { StaticScopeProvider } from "../../components/scope/ScopeContext";
import { turnFromTrace } from "../Ask";
import { type Turn, convTurnFromStored, turnFromFinal } from "../askReducer";
import { AnswerTurn } from "./AnswerTurn";
import { convTurnFromTrace } from "./ConversationAsk";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return { ...actual, api: vi.fn(), chunkView: vi.fn(() => new Promise(() => undefined)) };
});
vi.mock("../../api/endpoints", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/endpoints")>();
  return { ...actual, listVerifications: vi.fn().mockResolvedValue([]) };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const SHA = "c".repeat(64);
const CROP = `/derived/pages/${SHA}/0002-f01.png`;
const MARKDOWN = "The nameplate reads 5 MPa [1].";
const CITATIONS: Citation[] = [
  {
    cite_id: 1,
    kind: "chunk",
    ref_id: "chunk-1",
    title: "Synthetic manual",
    page_kind: null,
    source_type: "pdf",
    language: "en",
    page: 2,
    visual: true,
  },
];
const PICTURES: AnswerPicture[] = [
  { cite_id: 1, chunk_id: "chunk-1", url: CROP, page: 2, page_url: null, label: null },
];

const ANSWER: TraceAnswer = {
  answer_id: "a-1",
  markdown: MARKDOWN,
  status: "confirmed",
  answer_language: "en",
  answer_language_requested: "auto",
  created_at: "2026-12-10T12:00:00Z",
  composer_version: "v2",
  coverage: null,
  citations: CITATIONS,
  citations_reason: "persisted",
  tensions_rendered: [],
  post_check: null,
  pictures: PICTURES,
};

const TRACE = {
  ...fixtureSynthTrace,
  trace_id: "t-1",
  query: "What does the nameplate read?",
  answer: ANSWER,
} as TraceRow;

function renderTurn(t: Turn | null) {
  expect(t).not.toBeNull();
  return show(
    <AnswerTurn
      turn={t as Turn}
      activeCiteId={null}
      hoverCiteId={null}
      hideCitations={false}
      onToggleHide={() => {}}
      onCiteClick={() => {}}
      onCiteHover={() => {}}
      citeLabel={() => undefined}
    />,
  );
}

function show(ui: ReactElement) {
  return render(
    <StaticScopeProvider scope="corpus">
      <MemoryRouter>{ui}</MemoryRouter>
    </StaticScopeProvider>,
  );
}

const inlinePicture = () =>
  screen.getByRole("group", { name: "Picture cited as source 1" }).querySelector("img");

describe("cited pictures reach the screen on every answer path (R-147-23)", () => {
  it("a live final frame (single-shot and conversation turns both build through turnFromFinal)", () => {
    const final: AskFinal = {
      answer_id: "a-1",
      status: "confirmed",
      markdown: MARKDOWN,
      citations: CITATIONS,
      query_language: "en",
      pictures: PICTURES,
    };
    renderTurn(turnFromFinal(final, "q", "t-1"));
    expect(inlinePicture()?.getAttribute("src")).toBe(CROP);
  });

  it("a stored trace re-opened in Ask", () => {
    renderTurn(turnFromTrace(TRACE));
    expect(inlinePicture()?.getAttribute("src")).toBe(CROP);
  });

  it("a stored single trace opened as a conversation", () => {
    renderTurn(convTurnFromTrace(TRACE));
    expect(inlinePicture()?.getAttribute("src")).toBe(CROP);
  });

  it("a stored conversation turn", () => {
    const stored: ConversationTurn = {
      trace_id: "t-1",
      turn_index: 0,
      attempt: 1,
      turn_kind: "initial",
      user_text: "What does the nameplate read?",
      standalone_query: null,
      interpretation: null,
      finished_at: "2026-12-10T12:00:00Z",
      turn_error: null,
      interrupted: false,
      answer: ANSWER,
      attempts: 1,
    };
    renderTurn(convTurnFromStored(stored));
    expect(inlinePicture()?.getAttribute("src")).toBe(CROP);
  });

  it("the Inspector's answer panel", () => {
    show(<AnswerPanel trace={TRACE} />);
    expect(inlinePicture()?.getAttribute("src")).toBe(CROP);
  });

  it("an older server (no pictures key) renders the answer with no picture", () => {
    const older: TraceAnswer = { ...ANSWER };
    delete older.pictures;
    renderTurn(turnFromTrace({ ...TRACE, answer: older }));
    expect(screen.queryByRole("group", { name: /Picture cited/ })).toBeNull();
    expect(screen.getByText(/The nameplate reads 5 MPa/)).toBeTruthy();
  });
});
