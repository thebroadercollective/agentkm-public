// State machine for the Ask page (session 138 lane L-A; replaces the Wave 3b draft-rendering reducer).
//
// OI-777: NO draft text is ever kept or rendered. Draft `token` deltas only advance a character COUNT and the
// "Writing" step; the answer the page shows is the `final` event's markdown (or a stored answer loaded from
// GET /traces/{id}). The stream reports its state through `progress` frames (open vocabulary, any of them may
// be missing): retrieving -> composing -> reasoning* -> (first token = writing, derived here) -> revising? ->
// checking -> final. The stepper is built from what ARRIVES: a missing stage is marked skipped once a later
// one starts, an unknown stage is inserted after the active step and shown as-is.
// OI-778: there is no replaced/flagged notice any more; the status is kept on the turn for the record only.
import type {
  AnswerPicture,
  AnswerStatus,
  AskFinal,
  AskInterpretation,
  AskMeta,
  Citation,
  CitationsReason,
  Conversation,
  ConversationDetail,
  ConversationTurn,
  CoverageRecord,
  StoredInterpretation,
  TurnKind,
  TurnNotice,
} from "../api/types";

export type AskPhase = "idle" | "running" | "loading" | "done" | "error";

export type StepStatus = "pending" | "active" | "done" | "skipped" | "failed";

export interface Step {
  key: string;
  label: string;
  status: StepStatus;
  startedAt: number | null;
  endedAt: number | null;
}

/** One question + its delivered answer. Today a thread has one turn; OI-789 will stack several. */
export interface Turn {
  traceId: string | null;
  query: string;
  /** The delivered markdown exactly as the server sent / stored it (coverage line included). */
  markdown: string;
  status: AnswerStatus;
  /** Delivered citations in DELIVERED numbering, or null when they cannot be reconstructed (old answer). */
  citations: Citation[] | null;
  citationsReason: CitationsReason | "live";
  /** R-147-23 (lane s147-inlinepics): the cited pictures the server named, shown under the citing sentence. Absent or
   * empty = none (an older server, an older answer). */
  pictures?: AnswerPicture[];
  /** The stored post_check (undefined on a live answer: the stream does not carry it). */
  postCheck?: Record<string, unknown> | null;
  coverage?: CoverageRecord | null;
  answerLanguage: string | null;
  createdAt: string | null;
  origin: "live" | "stored";
}

export interface AskState {
  phase: AskPhase;
  query: string;
  /** "auto" or an explicit answer language code (OI-780). */
  answerLanguage: string;
  traceId: string | null;
  steps: Step[];
  /** Latest reasoning-trace character count (a count, never the trace). */
  reasoningChars: number | null;
  /** Characters of draft received so far — the draft TEXT is discarded (OI-777). */
  draftChars: number;
  startedAt: number | null;
  turn: Turn | null;
  error: string | null;
}

export type AskAction =
  | { type: "start"; query: string; answerLanguage?: string; now?: number }
  | { type: "meta"; traceId: string }
  | { type: "progress"; stage: string; reasoningChars?: number; now?: number }
  | { type: "token"; delta: string; now?: number }
  | { type: "final"; final: AskFinal; now?: number }
  | { type: "error"; detail: string; now?: number }
  | { type: "load"; traceId: string }
  | { type: "loaded"; turn: Turn }
  | { type: "loadError"; traceId: string; detail: string }
  | { type: "reset" };

/** Step labels for the stages the backend names (plus the derived "writing" and the terminal "done"). */
export const STEP_LABELS: Record<string, string> = {
  retrieving: "Searching",
  reasoning: "Reasoning",
  writing: "Writing",
  revising: "Revising",
  checking: "Checking citations",
  done: "Done",
};

/** Backend stage -> step key. `composing` (synthesis path) opens the reasoning step. */
const STAGE_TO_STEP: Record<string, string> = {
  retrieving: "retrieving",
  composing: "reasoning",
  reasoning: "reasoning",
  revising: "revising",
  checking: "checking",
};

const BASE_STEPS = ["retrieving", "reasoning", "writing", "checking", "done"];

function titleCase(stage: string): string {
  const s = stage.replace(/[_-]+/g, " ").trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "Working";
}

function newStep(key: string, label?: string): Step {
  return {
    key,
    label: label ?? STEP_LABELS[key] ?? titleCase(key),
    status: "pending",
    startedAt: null,
    endedAt: null,
  };
}

export function initialSteps(): Step[] {
  return BASE_STEPS.map((k) => newStep(k));
}

export const initialAskState: AskState = {
  phase: "idle",
  query: "",
  answerLanguage: "auto",
  traceId: null,
  steps: initialSteps(),
  reasoningChars: null,
  draftChars: 0,
  startedAt: null,
  turn: null,
  error: null,
};

function close(step: Step, now: number): Step {
  if (step.status === "active") return { ...step, status: "done", endedAt: now };
  if (step.status === "pending") return { ...step, status: "skipped" };
  return step;
}

/** Make `key` the active step: earlier steps close (done, or skipped if they never ran); a step not in the
 * list (revising, an unknown stage) is inserted right after the current active step. Never moves backwards
 * onto a finished step. */
export function activateStep(steps: Step[], key: string, now: number, label?: string): Step[] {
  let list = steps;
  let idx = list.findIndex((s) => s.key === key);
  if (idx === -1) {
    const activeIdx = list.findIndex((s) => s.status === "active");
    const lastStarted = list.reduce((acc, s, i) => (s.status !== "pending" ? i : acc), -1);
    const at = (activeIdx !== -1 ? activeIdx : lastStarted) + 1;
    list = [...list.slice(0, at), newStep(key, label), ...list.slice(at)];
    idx = at;
  }
  const target = list[idx];
  if (target.status === "active") return list;
  if (target.status === "done" || target.status === "skipped" || target.status === "failed") {
    // A repeated stage that already finished (e.g. a second `retrieving`): keep the record as is.
    return list;
  }
  return list.map((s, i) => {
    if (i < idx) return close(s, now);
    if (i === idx) return { ...s, status: "active", startedAt: now, endedAt: null };
    return s;
  });
}

function finishSteps(steps: Step[], now: number): Step[] {
  const withDone = activateStep(steps, "done", now);
  return withDone.map((s) => (s.key === "done" ? { ...s, status: "done", endedAt: now } : s));
}

export function turnFromFinal(final: AskFinal, query: string, traceId: string | null): Turn {
  return {
    traceId,
    query,
    markdown: final.markdown,
    status: final.status,
    citations: final.citations ?? [],
    citationsReason: "live",
    pictures: final.pictures ?? [],
    postCheck: undefined,
    coverage: null,
    answerLanguage: null,
    createdAt: null,
    origin: "live",
  };
}

export function askReducer(state: AskState, action: AskAction): AskState {
  const now = "now" in action && typeof action.now === "number" ? action.now : Date.now();
  switch (action.type) {
    case "start":
      return {
        ...initialAskState,
        phase: "running",
        query: action.query,
        answerLanguage: action.answerLanguage ?? state.answerLanguage,
        startedAt: now,
        steps: activateStep(initialSteps(), "retrieving", now),
      };
    case "meta":
      return { ...state, traceId: action.traceId };
    case "progress": {
      if (state.phase !== "running") return state;
      const key = STAGE_TO_STEP[action.stage] ?? action.stage;
      return {
        ...state,
        steps: activateStep(state.steps, key, now),
        reasoningChars: action.reasoningChars ?? state.reasoningChars,
      };
    }
    case "token":
      if (state.phase !== "running") return state;
      return {
        ...state,
        // The first draft token = the model is WRITING (derived client-side, review M-1).
        steps: state.draftChars === 0 ? activateStep(state.steps, "writing", now) : state.steps,
        draftChars: state.draftChars + Array.from(action.delta).length,
      };
    case "final": {
      // Review m1: only a RUNNING ask accepts its final (a cancelled/reset ask's late final is ignored).
      if (state.phase !== "running") return state;
      const traceId = state.traceId;
      return {
        ...state,
        phase: "done",
        steps: finishSteps(state.steps, now),
        turn: turnFromFinal(action.final, state.query, traceId),
        error: null,
      };
    }
    case "error":
      if (state.phase !== "running") return state;
      return {
        ...state,
        phase: "error",
        steps: state.steps.map((s) =>
          s.status === "active" ? { ...s, status: "failed", endedAt: now } : s,
        ),
        error: action.detail,
      };
    case "load":
      return { ...initialAskState, phase: "loading", traceId: action.traceId };
    case "loaded":
      return {
        ...initialAskState,
        phase: "done",
        traceId: action.turn.traceId,
        query: action.turn.query,
        turn: action.turn,
      };
    case "loadError":
      return { ...initialAskState, phase: "error", traceId: action.traceId, error: action.detail };
    case "reset":
      return { ...initialAskState, answerLanguage: state.answerLanguage };
    default:
      return state;
  }
}

// ---------------------------------------------------------------------------
// Conversational Ask (session 141, DESIGN §4/§9, API-CONTRACT v1). The conversation page's state is
// {conversation, turns[], running}: starting a turn NO LONGER resets the thread (only `convReset` = New
// conversation does), a turn's final is appended — or replaces the turn it retried — and every `[n]` is the
// conversation-GLOBAL number, so the sources table is keyed by it. The single-turn `askReducer` above stays
// as is: it is the page rendered while `[conversation].enabled` is false (DESIGN §2.6).
// ---------------------------------------------------------------------------

/** One numbered source of the conversation (cite_id = its global number). */
export interface ConvSource {
  citeN: number;
  citation: Citation;
  /** False when the stored source no longer resolves (GET /conversations/{id} `available`). */
  available: boolean;
  /** The trace that first delivered it (null when that trace was pruned, or not yet known). */
  firstTraceId: string | null;
  /** Pages only: the revision the delivering turn saw (DESIGN §5.3; null/absent = not recorded). */
  rev?: number | null;
}

export interface ConvMeta {
  /** Null until the server has created the conversation (first `meta` frame). */
  conversationId: string | null;
  title: string;
  /** The conversation's stored answer language (null = Auto). */
  answerLanguage: string | null;
  starred: boolean;
  archived: boolean;
  kbChanged: boolean;
  /** Global number -> source, in number order when listed. */
  sources: Record<number, ConvSource>;
}

/** A turn of the thread: today's Turn plus its place in the conversation (DESIGN §9). `query` = the user's text. */
export interface ConvTurn extends Turn {
  turnIndex: number;
  kind: TurnKind;
  userText: string;
  /** How the server read this follow-up (null on turn 0, a consolidation, or an old turn). */
  reading: AskInterpretation | null;
  attempt: number;
  attempts: number;
  /** The turn ended without an answer (`turn_error`), or was interrupted (lease expired). */
  turnError: string | null;
  interrupted: boolean;
  /** A stored turn with no answer, no error, not interrupted and not finished: it is still running elsewhere
   * (another tab / device holds its lease). Absent = false. */
  stillRunning?: boolean;
  /** R-141-21: the server read this follow-up as a topic switch (the "start a new chat" banner). Absent = none. */
  notice?: TurnNotice | null;
}

export interface RunningTurn {
  userText: string;
  /** Known once `meta` arrives (or, for a retry, the retried turn's index). */
  turnIndex: number | null;
  attempt: number | null;
  /** The visible turn this run replaces (Retry), null for a new turn. */
  retryOf: string | null;
  action: "ask" | "consolidate";
  /** "Reading your follow-up" runs first on every follow-up (DESIGN §4.1). */
  followUp: boolean;
  answerLanguage: string;
  traceId: string | null;
  reading: AskInterpretation | null;
  /** R-141-21: the `notice` frame, once it arrives (absent = none yet). */
  notice?: TurnNotice | null;
  /** R-141-25: the server paused this question at a topic switch (`topic_switch_choice`): nothing ran past the
   * interpreter and the turn is not part of the thread until the user picks "Continue in this thread" or "Start a
   * new chat". Absent = false. */
  awaitingChoice?: boolean;
  steps: Step[];
  reasoningChars: number | null;
  draftChars: number;
  /** `writing_section` frames (Consolidate): section k of n. */
  section: { k: number; of: number } | null;
  startedAt: number;
  error: string | null;
}

export interface ConvState {
  /** Loading a stored conversation (resume) vs ready; `loadError` when it could not be opened. */
  load: "ready" | "loading" | "error";
  loadError: string | null;
  conversation: ConvMeta | null;
  turns: ConvTurn[];
  running: RunningTurn | null;
}

export const initialConvState: ConvState = {
  load: "ready",
  loadError: null,
  conversation: null,
  turns: [],
  running: null,
};

export type ConvAction =
  | {
      type: "convStart";
      userText: string;
      answerLanguage: string;
      action?: "ask" | "consolidate";
      retryOf?: string | null;
      now?: number;
    }
  | { type: "convMeta"; meta: AskMeta; now?: number }
  | {
      type: "convProgress";
      stage: string;
      reasoningChars?: number;
      section?: number;
      of?: number;
      now?: number;
    }
  | { type: "convInterpretation"; interpretation: AskInterpretation; now?: number }
  | { type: "convNotice"; notice: TurnNotice }
  | { type: "convChoice"; notice: TurnNotice; now?: number }
  | { type: "convTitle"; conversationId: string; title: string }
  | { type: "convToken"; delta: string; now?: number }
  | { type: "convFinal"; final: AskFinal; now?: number }
  | { type: "convError"; detail: string; now?: number }
  | { type: "convCancel" }
  | { type: "convLoad"; conversationId: string }
  | { type: "convLoaded"; detail: ConversationDetail }
  | { type: "convLoadedTrace"; turn: ConvTurn }
  | { type: "convLoadError"; detail: string }
  | { type: "convPatched"; conversation: Conversation }
  | { type: "convReset" };

/** Conversation-page step labels: the interpreter's step first (DESIGN §4.1), then today's. */
export const CONV_STEP_LABELS: Record<string, string> = {
  interpreting: "Reading your follow-up",
  outlining: "Outlining",
  writing_section: "Writing sections",
  ...STEP_LABELS,
};

const CONV_STAGE_TO_STEP: Record<string, string> = {
  interpreting: "interpreting",
  ...STAGE_TO_STEP,
};

/** The conversation title the client shows before the server's (DESIGN §4.4: the first question, 80 chars). */
export function defaultTitle(text: string): string {
  const cps = Array.from(text.replace(/\s+/g, " ").trim());
  return cps.length <= 80 ? cps.join("") : `${cps.slice(0, 79).join("").trimEnd()}…`;
}

/** A consolidation (DESIGN §6.8) runs no search: outline -> sections in parallel -> checks. The single-call path
 * reports `composing` / tokens instead; those steps are inserted when they arrive and the outline steps are then
 * shown as "not needed". */
const CONSOLIDATE_STEPS = ["outlining", "writing_section", "checking", "done"];

export function convSteps(followUp: boolean, action: "ask" | "consolidate" = "ask"): Step[] {
  const keys =
    action === "consolidate"
      ? CONSOLIDATE_STEPS
      : followUp
        ? ["interpreting", ...BASE_STEPS]
        : BASE_STEPS;
  return keys.map((k) => newStep(k, CONV_STEP_LABELS[k]));
}

/** A source payload (stored `payload` or a `sources_added` row) as a Citation carrying its GLOBAL number. */
export function sourceCitation(citeN: number, payload: Record<string, unknown>): Citation {
  const rest: Record<string, unknown> = { ...payload };
  delete rest.cite_n;
  return { ...rest, cite_id: citeN } as unknown as Citation;
}

/** `cite`, the record of its first delivery, as the newest delivery `fresh` shows it (R-147-197): the document's
 * title is display state, so it is set when `fresh` has one and removed when it has none. Always a new object: a view
 * loaded for an earlier delivery (CitationRail) is told apart by it. */
function shownAs(cite: Citation, fresh: Citation): Citation {
  const out: Record<string, unknown> = { ...cite };
  delete out.display_title;
  if ("display_title" in fresh && fresh.display_title) out.display_title = fresh.display_title;
  return out as unknown as Citation;
}

function withSources(
  sources: Record<number, ConvSource>,
  added: ConvSource[],
): Record<number, ConvSource> {
  if (added.length === 0) return sources;
  const next = { ...sources };
  // A number is assigned once per conversation (DESIGN §5.3): an existing entry is never overwritten, only its
  // display title follows the delivery.
  for (const s of added) {
    const had = next[s.citeN];
    next[s.citeN] = had ? { ...had, citation: shownAs(had.citation, s.citation) } : s;
  }
  return next;
}

/** An earlier turn's citations (its picture captions) show the titles of the newest delivery too. */
function withTitles(turn: ConvTurn, fresh: ReadonlyMap<number, Citation>): ConvTurn {
  if (!turn.citations?.some((c) => fresh.has(c.cite_id))) return turn;
  const citations = turn.citations.map((c) => {
    const f = fresh.get(c.cite_id);
    return f ? shownAs(c, f) : c;
  });
  return { ...turn, citations };
}

function emptyMeta(title: string): ConvMeta {
  return {
    conversationId: null,
    title,
    answerLanguage: null,
    starred: false,
    archived: false,
    kbChanged: false,
    sources: {},
  };
}

/** No answer, no error, not interrupted and no `finished_at`: the turn's lease is still held (API-CONTRACT §2). */
function stillRunningStored(t: ConversationTurn): boolean {
  return !t.answer && !t.turn_error && !t.interrupted && !t.finished_at;
}

/** A page source's revision from its payload (`rev` on page blocks; absent elsewhere). */
function payloadRev(payload: Record<string, unknown> | null | undefined): number | null {
  const r = payload?.rev;
  return typeof r === "number" && Number.isInteger(r) ? r : null;
}

/** The English text a stored topic switch shows when its record carries the flag but no message (API-CONTRACT v1.4 §8:
 * the server writes the message; this is only the degraded-safe fallback). */
export const TOPIC_SWITCH_FALLBACK =
  "This looks like a new topic. Start a new chat for the best accuracy — continuing here will reduce answer accuracy.";

/** R-141-21: a stored interpretation's notice — its own `notice`, else the fallback when `topic_switch` is true. */
export function noticeFromStored(i: StoredInterpretation | null | undefined): TurnNotice | null {
  if (!i) return null;
  const n = i.notice;
  if (n && n.kind === "topic_switch" && typeof n.message === "string" && n.message.trim() !== "")
    return n;
  return i.topic_switch === true ? { kind: "topic_switch", message: TOPIC_SWITCH_FALLBACK } : null;
}

/** A stored conversation turn -> the thread's turn, exactly as delivered (re-render, never re-run: DESIGN §2.5). */
export function convTurnFromStored(t: ConversationTurn): ConvTurn {
  const a = t.answer;
  return {
    traceId: t.trace_id,
    query: t.user_text,
    markdown: a?.markdown ?? "",
    status: a?.status ?? "confirmed",
    citations: a ? a.citations : [],
    citationsReason: a ? a.citations_reason : "persisted",
    pictures: a?.pictures ?? [],
    postCheck: a ? ((a.post_check as Record<string, unknown> | null) ?? null) : null,
    coverage: a?.coverage ?? null,
    answerLanguage: a?.answer_language ?? null,
    createdAt: a?.created_at ?? t.finished_at,
    origin: "stored",
    turnIndex: t.turn_index,
    kind: t.turn_kind,
    userText: t.user_text,
    reading: t.interpretation,
    attempt: t.attempt,
    attempts: t.attempts,
    turnError: a
      ? null
      : (t.turn_error ??
        (t.interrupted || stillRunningStored(t) ? null : "This turn has no answer.")),
    interrupted: t.interrupted,
    stillRunning: stillRunningStored(t),
    notice: noticeFromStored(t.interpretation),
  };
}

/** Does this turn carry an answer (not an error / interrupted / empty placeholder)? */
export function turnAnswered(t: ConvTurn): boolean {
  return t.turnError === null && !t.interrupted && t.stillRunning !== true;
}

function placeTurn(turns: ConvTurn[], turn: ConvTurn): ConvTurn[] {
  const at = turns.findIndex((t) => t.turnIndex === turn.turnIndex);
  if (at === -1) return [...turns, turn].sort((a, b) => a.turnIndex - b.turnIndex);
  return turns.map((t, i) => (i === at ? turn : t));
}

export function convReducer(state: ConvState, action: ConvAction): ConvState {
  const now = "now" in action && typeof action.now === "number" ? action.now : Date.now();
  const run = state.running;
  switch (action.type) {
    case "convStart": {
      // One running turn at a time (the server says 409 too); a question paused at a topic switch is not running.
      if (run && run.error === null && !run.awaitingChoice) return state;
      // A pre-0063 single trace opened at /ask/<trace_id> has turns but no conversation id: asking there
      // starts a NEW conversation (no conversation_id is sent), so the thread and its sources table start
      // fresh. Keeping the old turn would let the new turn 0 replace it and let the old trace's [n] shadow
      // the new answer's [n] (review U-1; DESIGN §2 principles 1-2).
      const base: ConvState =
        state.conversation !== null &&
        state.conversation.conversationId === null &&
        state.turns.length > 0
          ? initialConvState
          : state;
      const kind = action.action ?? "ask";
      const retried = action.retryOf
        ? base.turns.find((t) => t.traceId === action.retryOf)
        : undefined;
      // "Try again" on a live turn that failed after `meta`: the server already holds that trace, so the
      // new attempt is of the failed turn (its index), not a new turn (review U-2).
      const retriedRun =
        !retried && action.retryOf && run && run.traceId === action.retryOf ? run : null;
      const retriedIndex = retried ? retried.turnIndex : (retriedRun?.turnIndex ?? null);
      const followUp =
        kind === "ask" && (retriedIndex !== null ? retriedIndex > 0 : base.turns.length > 0);
      const steps = convSteps(followUp, kind);
      return {
        ...base,
        conversation: base.conversation ?? emptyMeta(defaultTitle(action.userText)),
        running: {
          userText: action.userText,
          turnIndex: retriedIndex,
          attempt: null,
          retryOf: retried ? (retried.traceId ?? null) : retriedRun ? retriedRun.traceId : null,
          action: kind,
          followUp,
          answerLanguage: action.answerLanguage,
          traceId: null,
          reading: null,
          steps: kind === "ask" ? activateStep(steps, steps[0].key, now) : steps,
          reasoningChars: null,
          draftChars: 0,
          section: null,
          startedAt: now,
          error: null,
        },
      };
    }
    case "convMeta": {
      if (!run || run.error !== null) return state;
      const m = action.meta;
      const conv = state.conversation ?? emptyMeta(defaultTitle(run.userText));
      return {
        ...state,
        conversation:
          m.conversation_id && conv.conversationId !== m.conversation_id
            ? { ...conv, conversationId: m.conversation_id }
            : conv,
        running: {
          ...run,
          traceId: m.trace_id,
          turnIndex: m.turn_index ?? run.turnIndex,
          attempt: m.attempt ?? run.attempt,
        },
      };
    }
    case "convProgress": {
      if (!run || run.error !== null) return state;
      const key = CONV_STAGE_TO_STEP[action.stage] ?? action.stage;
      return {
        ...state,
        running: {
          ...run,
          steps: activateStep(run.steps, key, now, CONV_STEP_LABELS[key]),
          reasoningChars: action.reasoningChars ?? run.reasoningChars,
          section:
            action.stage === "writing_section" &&
            typeof action.section === "number" &&
            typeof action.of === "number"
              ? { k: action.section, of: action.of }
              : run.section,
        },
      };
    }
    case "convInterpretation": {
      if (!run || run.error !== null) return state;
      // A reshape runs no search (DESIGN §6.3; rehearsal F7): drop the still-pending Searching step so the stepper
      // never shows a search that was not meant to run (retrieving is ALWAYS_RUN: a skipped one reads as missing).
      const steps =
        action.interpretation.kind === "reshape"
          ? run.steps.filter((s) => !(s.key === "retrieving" && s.status === "pending"))
          : run.steps;
      return { ...state, running: { ...run, reading: action.interpretation, steps } };
    }
    case "convNotice":
      if (!run || run.error !== null || action.notice?.kind !== "topic_switch") return state;
      return { ...state, running: { ...run, notice: action.notice } };
    case "convChoice":
      // R-141-25: the stream ended with the choice; the steps after "Reading your follow-up" never ran.
      if (!run || run.error !== null) return state;
      return {
        ...state,
        running: {
          ...run,
          notice: action.notice,
          awaitingChoice: true,
          steps: run.steps.map((s) =>
            s.status === "active"
              ? { ...s, status: "done", endedAt: now }
              : s.status === "pending"
                ? { ...s, status: "skipped" }
                : s,
          ),
        },
      };
    case "convTitle":
      if (!state.conversation || state.conversation.conversationId !== action.conversationId)
        return state;
      return { ...state, conversation: { ...state.conversation, title: action.title } };
    case "convToken":
      if (!run || run.error !== null) return state;
      return {
        ...state,
        running: {
          ...run,
          steps: run.draftChars === 0 ? activateStep(run.steps, "writing", now) : run.steps,
          draftChars: run.draftChars + Array.from(action.delta).length,
        },
      };
    case "convFinal": {
      // Only a RUNNING turn accepts its final (a cancelled turn's late final is ignored, as on the single page).
      if (!run || run.error !== null) return state;
      const f = action.final;
      const turnIndex = f.turn_index ?? run.turnIndex ?? state.turns.length;
      const previous = state.turns.find((t) => t.turnIndex === turnIndex);
      const turn: ConvTurn = {
        // `answerLanguage` stays null on a live turn: the stream carries the QUERY language only.
        ...turnFromFinal(f, run.userText, run.traceId),
        turnIndex,
        kind: f.turn_kind ?? (run.action === "consolidate" ? "consolidated" : "initial"),
        userText: run.userText,
        reading: run.reading,
        notice: f.notice ?? run.notice ?? null,
        attempt: f.attempt ?? run.attempt ?? 1,
        attempts: Math.max(previous?.attempts ?? 0, f.attempt ?? run.attempt ?? 1),
        turnError: null,
        interrupted: false,
      };
      const conv = state.conversation ?? emptyMeta(defaultTitle(run.userText));
      const added = (f.sources_added ?? []).map((s) => ({
        citeN: s.cite_n,
        citation: sourceCitation(s.cite_n, s as Record<string, unknown>),
        available: true,
        firstTraceId: run.traceId,
        rev: payloadRev(s as Record<string, unknown>),
      }));
      // Every delivered citation is a conversation source too (a server that omits `sources_added` still lists it).
      const delivered = (f.citations ?? []).map((c) => ({
        citeN: c.cite_id,
        citation: c,
        available: true,
        firstTraceId: run.traceId,
        rev: payloadRev(c as unknown as Record<string, unknown>),
      }));
      const fresh = new Map([...added, ...delivered].map((x) => [x.citeN, x.citation]));
      return {
        ...state,
        conversation: {
          ...conv,
          conversationId: f.conversation_id ?? conv.conversationId,
          sources: withSources(withSources(conv.sources, added), delivered),
          // A turn just ran against the CURRENT knowledge base, so "the KB changed since this conversation" no longer
          // holds (the server's marker is now this turn's) — review r1 F2.
          kbChanged: false,
        },
        turns: placeTurn(
          state.turns.map((t) => withTitles(t, fresh)),
          turn,
        ),
        running: null,
      };
    }
    case "convError":
      if (!run || run.error !== null) return state;
      return {
        ...state,
        running: {
          ...run,
          steps: run.steps.map((s) =>
            s.status === "active" ? { ...s, status: "failed", endedAt: now } : s,
          ),
          error: action.detail,
        },
      };
    case "convCancel":
      return { ...state, running: null };
    case "convLoad":
      return { ...initialConvState, load: "loading" };
    case "convLoaded": {
      const d = action.detail;
      const sources: Record<number, ConvSource> = {};
      for (const s of d.sources ?? []) {
        sources[s.cite_n] = {
          citeN: s.cite_n,
          citation: sourceCitation(s.cite_n, (s.payload ?? {}) as Record<string, unknown>),
          available: s.available,
          firstTraceId: s.first_trace_id,
          rev:
            typeof s.rev === "number"
              ? s.rev
              : payloadRev(s.payload as Record<string, unknown> | null),
        };
      }
      return {
        load: "ready",
        loadError: null,
        conversation: {
          conversationId: d.conversation.conversation_id,
          title: d.conversation.title,
          answerLanguage: d.conversation.answer_language,
          starred: d.conversation.starred,
          archived: d.conversation.archived,
          kbChanged: d.kb_changed,
          sources,
        },
        turns: [...(d.turns ?? [])]
          .sort((a, b) => a.turn_index - b.turn_index)
          .map(convTurnFromStored),
        running: null,
      };
    }
    case "convLoadedTrace": {
      // A pre-0063 single trace (not materialised): a one-turn thread with no conversation id yet.
      const t = action.turn;
      const sources: Record<number, ConvSource> = {};
      for (const c of t.citations ?? [])
        sources[c.cite_id] = {
          citeN: c.cite_id,
          citation: c,
          available: true,
          firstTraceId: t.traceId,
          rev: payloadRev(c as unknown as Record<string, unknown>),
        };
      return {
        load: "ready",
        loadError: null,
        conversation: { ...emptyMeta(defaultTitle(t.userText)), sources },
        turns: [t],
        running: null,
      };
    }
    case "convLoadError":
      return { ...initialConvState, load: "error", loadError: action.detail };
    case "convPatched": {
      const c = action.conversation;
      const conv = state.conversation ?? emptyMeta(c.title);
      if (conv.conversationId !== null && conv.conversationId !== c.conversation_id) return state;
      return {
        ...state,
        conversation: {
          ...conv,
          conversationId: c.conversation_id,
          title: c.title,
          answerLanguage: c.answer_language,
          starred: c.starred,
          archived: c.archived,
        },
      };
    }
    case "convReset":
      return initialConvState;
    default:
      return state;
  }
}
