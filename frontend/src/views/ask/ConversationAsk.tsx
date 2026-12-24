// The conversation Ask page (session 141 lane UISHELL; DESIGN §4.1-§4.5, §9; API-CONTRACT v1). Rendered only when
// GET /ask/languages says `conversations: true` — otherwise Ask.tsx renders today's single-turn page.
//
// A conversation is a vertical list of turns; each follow-up shows how it was READ (ReadingChip) above its answer.
// The composer docks under the last turn; while a turn runs the stepper opens with "Reading your follow-up".
// Every [n] is the conversation-GLOBAL number, so the rail lists the conversation's sources grouped per §4.2 and a
// mark behaves the same in every turn. Routes: /ask/c/:conversationId (+ #t<n>) resumes a conversation from stored
// rows (re-render, never re-run); /ask/:traceId resolves the trace and redirects to its conversation.
import {
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import { useLocation, useNavigate, useParams } from "react-router-dom";

import { ApiError, api } from "../../api/client";
import {
  type ExportFormat,
  cancelConversationTurn,
  fetchConversationExportFile,
  getConversation,
  getTrace,
  getVerifyConfig,
  patchConversation,
} from "../../api/endpoints";
import { askStream } from "../../api/sse";
import type {
  AnswerLanguage,
  Conversation,
  TraceRow,
  UserCtx,
  VerificationResult,
} from "../../api/types";
import { citeName } from "../../components/CitationRail";
import { SourcesDrawer } from "../../components/SourcesDrawer";
import { answerLanguagesShared } from "../../components/shell/lever";
import { CONVERSATION_PATCHED_EVENT } from "../../components/shell/useConversations";
import { notifyThreadsChanged } from "../../components/shell/useThreads";
import { Button, Icon, IconButton, PageHeader, StatusLine } from "../../components/ui";
import pageStyles from "../Ask.module.css";
import { type ConvTurn, convReducer, initialConvState, turnAnswered } from "../askReducer";
import { AnswerTurn } from "./AnswerTurn";
import { type CiteHandlers, CiteText } from "./CiteRefs";
import { Composer } from "./Composer";
import styles from "./ConversationAsk.module.css";
import { ConversationSources } from "./ConversationSources";
import { KbChangedNotice } from "./KbChangedNotice";
import { OpenTraceDialog } from "./OpenTraceDialog";
import { ReadingChip } from "./ReadingChip";
import { StageStepper } from "./StageStepper";
import { TopicSwitchNotice } from "./TopicSwitchNotice";
import { ExportMenu } from "./ExportMenu";
import { VerifyButton, type VerifyConfigState, VerifyResults } from "./VerifyPanel";
import {
  CONSOLIDATE_MIN_TURNS,
  KIND_LABEL,
  answeredCount,
  consolidateReady,
  conversationMarkdown,
  conversationPath,
  parseTurnHash,
  railGroups,
} from "./conversationModel";
import {
  copyToClipboard,
  HIDE_CITES_KEY,
  LAST_CONVERSATION_KEY,
  SOURCES_COLLAPSED_KEY,
  SOURCES_WIDTH_KEY,
  readKey,
  writeKey,
} from "./storage";
import { useScope } from "../../components/scope/ScopeContext";

const RAIL_MIN = 280;
const RAIL_MAX = 560;
const RAIL_DEFAULT = 360;

function clampWidth(n: number): number {
  return Math.round(Math.min(RAIL_MAX, Math.max(RAIL_MIN, n)));
}

/** A stored single trace (not part of a conversation) -> a one-turn thread. Null when it has no answer row. */
export function convTurnFromTrace(t: TraceRow): ConvTurn | null {
  const a = t.answer;
  if (!a) return null;
  return {
    traceId: t.trace_id,
    query: t.query ?? "",
    markdown: a.markdown,
    status: a.status,
    citations: a.citations,
    citationsReason: a.citations_reason,
    pictures: a.pictures ?? [],
    postCheck: (a.post_check as Record<string, unknown> | null) ?? null,
    coverage: a.coverage,
    answerLanguage: a.answer_language,
    createdAt: a.created_at,
    origin: "stored",
    turnIndex: 0,
    kind: "initial",
    userText: t.query ?? "",
    reading: null,
    attempt: 1,
    attempts: 1,
    turnError: null,
    interrupted: false,
  };
}

/** localStorage: dismissed topic-switch notices (R-141-21), newest last, capped. */
export const DISMISSED_NOTICES_KEY = "km-ask-dismissed-topic-notices";
const DISMISSED_NOTICES_MAX = 200;

function readDismissedNotices(): string[] {
  try {
    const v: unknown = JSON.parse(readKey("local", DISMISSED_NOTICES_KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function writeDismissedNotices(keys: string[]): void {
  writeKey("local", DISMISSED_NOTICES_KEY, JSON.stringify(keys.slice(-DISMISSED_NOTICES_MAX)));
}

/** A turn's notice key: its trace (one per attempt), else its place in the conversation. */
export function noticeKey(conversationId: string | null, t: ConvTurn): string {
  return t.traceId ?? `${conversationId ?? "new"}:${t.turnIndex}`;
}

function loadErrorText(e: unknown, what: string): string {
  if (e instanceof ApiError && e.status === 404)
    return `No ${what} with this ID is visible to you.`;
  return e instanceof Error && e.message ? e.message : `The ${what} could not be opened.`;
}

/** Save `text` as a file (the export). Returns false when the browser cannot (no object URLs). */
export function saveTextFile(text: string, filename: string, type = "text/markdown"): boolean {
  return saveBlobFile(new Blob([text], { type: `${type};charset=utf-8` }), filename);
}

/** Save a Blob as a file (OI-805: every export format). Returns false when the browser cannot (no object URLs). */
export function saveBlobFile(blob: Blob, filename: string): boolean {
  if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function") return false;
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
  return true;
}

type Flash = { tone: "ok" | "error"; text: string } | null;

interface VerifyEntry {
  result: VerificationResult | null;
  error: string | null;
}

export function ConversationAsk() {
  const { conversationId: routeConversation, traceId: routeTrace } = useParams<{
    conversationId?: string;
    traceId?: string;
  }>();
  const location = useLocation();
  const navigate = useNavigate();
  const [state, dispatch] = useReducer(convReducer, initialConvState);
  const stateRef = useRef(state);
  stateRef.current = state;

  const [query, setQuery] = useState("");
  /** The conversation's language before the server has stored one (a new conversation). */
  const [draftConvLang, setDraftConvLang] = useState("auto");
  /** A one-turn override of the conversation's language (DESIGN §4.5); null = follow the conversation. */
  const [turnLang, setTurnLang] = useState<string | null>(null);
  const [langError, setLangError] = useState<string | null>(null);
  const [languages, setLanguages] = useState<AnswerLanguage[] | null>(null);
  const [user, setUser] = useState<UserCtx | null>(null);

  const [activeCite, setActiveCite] = useState<number | null>(null);
  const [activation, setActivation] = useState(0);
  const [markHover, setMarkHover] = useState<number | null>(null);
  const [railHover, setRailHover] = useState<number | null>(null);
  const [hideCites, setHideCites] = useState(() => readKey("local", HIDE_CITES_KEY) === "1");
  const [selectedTurn, setSelectedTurn] = useState<number | null>(null);
  const [announce, setAnnounce] = useState("");

  const [railWidth, setRailWidth] = useState(() => {
    const n = Number(readKey("local", SOURCES_WIDTH_KEY));
    return Number.isFinite(n) && n > 0 ? clampWidth(n) : RAIL_DEFAULT;
  });
  const [railCollapsed, setRailCollapsed] = useState(
    () => readKey("local", SOURCES_COLLAPSED_KEY) === "1",
  );

  const [verifyState, setVerifyState] = useState<VerifyConfigState>({ kind: "loading" });
  const [verify, setVerify] = useState<Record<string, VerifyEntry>>({});
  const [verifyBusy, setVerifyBusy] = useState<string | null>(null);
  const [starBusy, setStarBusy] = useState(false);
  const [starError, setStarError] = useState<string | null>(null);
  /** R-141-21: topic-switch notices the viewer dismissed, by turn key (a per-viewer convenience, browser storage). */
  const [dismissedNotices, setDismissedNotices] = useState<ReadonlySet<string>>(
    () => new Set(readDismissedNotices()),
  );
  /** The KB-changed notice was dismissed for this conversation (DESIGN §4.4). */
  const [kbDismissed, setKbDismissed] = useState<string | null>(null);
  /** Export / Copy conversation outcome, said once in words (never silent). */
  const [convFlash, setConvFlash] = useState<Flash>(null);
  const [exportBusy, setExportBusy] = useState<number | "all" | null>(null);

  const [openTrace, setOpenTrace] = useState(false);
  const [claimSources, setClaimSources] = useState<{ traceId: string; claim: string } | null>(null);
  const threadRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const askAbortRef = useRef<AbortController | null>(null);
  /** OI-807: a Cancel pressed before the run's `meta` frame named its trace: the stream is kept open (silently) until
   * `meta` arrives, then the server cancel is sent and the read is aborted. */
  const cancelPendingRef = useRef<AbortController | null>(null);
  /** The latest `sendCancel` (defined below), for the memoised `submit`'s stream callbacks. */
  const sendCancelRef = useRef<(conversationId: string, traceId: string) => void>(() => {});
  useEffect(
    () => () => {
      askAbortRef.current?.abort();
    },
    [],
  );

  useEffect(() => {
    let cancelled = false;
    // The lever was read from this same response: reuse it rather than fetch it again (U-6).
    answerLanguagesShared()
      .then((r) => !cancelled && setLanguages(Array.isArray(r?.languages) ? r.languages : null))
      .catch(() => !cancelled && setLanguages(null));
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    api<UserCtx>("/auth/me", { redirectOn401: false })
      .then((u) => !cancelled && setUser(u))
      .catch(() => !cancelled && setUser(null));
    return () => {
      cancelled = true;
    };
  }, []);
  // PUS-P5-X1 (session 142 lane E-UI): no Verify on a personal answer. A personal trace never goes to the external
  // verifier (R-141b-11; POST /answers/{id}/verify is a 404 for it), so in scope `mine` the button, the config read
  // and the verifications read are all absent. `isAdmin` gates nothing else in this view.
  const { scope } = useScope();
  const isAdmin = user?.role === "admin" && scope !== "mine";

  useEffect(() => {
    if (!isAdmin) return;
    let cancelled = false;
    getVerifyConfig()
      .then((cfg) => !cancelled && setVerifyState({ kind: "ready", config: cfg }))
      .catch((e: unknown) => {
        if (cancelled) return;
        setVerifyState({
          kind: "unavailable",
          reason:
            e instanceof ApiError && e.status === 404
              ? "Second opinions are not available on this server yet."
              : "The second-opinion setup could not be read.",
        });
      });
    return () => {
      cancelled = true;
    };
  }, [isAdmin]);

  // A rename / star / archive from the rail's Conversations list: the open conversation follows (its header title,
  // star, Copy conversation's title). Only the conversation on screen is patched — never a new, unsaved one.
  useEffect(() => {
    const onPatched = (e: Event) => {
      const c = (e as CustomEvent<Conversation | null>).detail;
      const open = stateRef.current.conversation?.conversationId;
      if (c && open && c.conversation_id === open)
        dispatch({ type: "convPatched", conversation: c });
    };
    window.addEventListener(CONVERSATION_PATCHED_EVENT, onPatched);
    return () => window.removeEventListener(CONVERSATION_PATCHED_EVENT, onPatched);
  }, []);

  const resetUi = () => {
    setActiveCite(null);
    setMarkHover(null);
    setRailHover(null);
    setVerify({});
    setClaimSources(null);
    setSelectedTurn(null);
    setTurnLang(null);
    setLangError(null);
    setStarError(null);
    setConvFlash(null);
  };

  // ---- routes ----
  // /ask/c/:id resumes a stored conversation (unless it is the one on screen, e.g. the one just created);
  // /ask/:traceId resolves the trace to its conversation and redirects (OI-783 links, OpenTraceDialog);
  // /ask restores the last conversation of this tab.
  useEffect(() => {
    const cur = stateRef.current;
    if (routeConversation) {
      writeKey("session", LAST_CONVERSATION_KEY, routeConversation);
      // The conversation on screen (incl. the one a running first turn just created) is never re-fetched; any
      // other one replaces it, cancelling a running turn (as leaving the page does).
      if (cur.conversation?.conversationId === routeConversation) return;
      askAbortRef.current?.abort();
      resetUi();
      dispatch({ type: "convLoad", conversationId: routeConversation });
      let cancelled = false;
      getConversation(routeConversation)
        .then((d) => !cancelled && dispatch({ type: "convLoaded", detail: d }))
        .catch(
          (e: unknown) =>
            !cancelled &&
            dispatch({ type: "convLoadError", detail: loadErrorText(e, "conversation") }),
        );
      return () => {
        cancelled = true;
      };
    }
    if (routeTrace) {
      askAbortRef.current?.abort();
      resetUi();
      dispatch({ type: "convLoad", conversationId: routeTrace });
      let cancelled = false;
      getTrace(routeTrace)
        .then((t) => {
          if (cancelled) return;
          if (t.conversation_id) {
            navigate(conversationPath(t.conversation_id, t.turn_index ?? null), { replace: true });
            return;
          }
          const turn = convTurnFromTrace(t);
          if (turn) dispatch({ type: "convLoadedTrace", turn });
          else dispatch({ type: "convLoadError", detail: "This question has no stored answer." });
        })
        .catch(
          (e: unknown) =>
            !cancelled && dispatch({ type: "convLoadError", detail: loadErrorText(e, "answer") }),
        );
      return () => {
        cancelled = true;
      };
    }
    if (cur.running || cur.turns.length > 0) return;
    const last = readKey("session", LAST_CONVERSATION_KEY);
    if (last) navigate(conversationPath(last), { replace: true });
    return undefined;
  }, [routeConversation, routeTrace, navigate]);

  // #t<n>: select that turn and bring it into view once it is rendered.
  const hashTurn = parseTurnHash(location.hash);
  const turnCount = state.turns.length;
  useEffect(() => {
    if (hashTurn === null || turnCount === 0) return;
    setSelectedTurn(hashTurn);
    const el = threadRef.current?.querySelector<HTMLElement>(`[data-turn="${hashTurn}"]`);
    if (el && typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "start" });
  }, [hashTurn, turnCount]);

  // ---- language (DESIGN §4.5) ----
  const conv = state.conversation;
  const convLang = conv?.conversationId ? (conv.answerLanguage ?? "auto") : draftConvLang;
  const composerLang = turnLang ?? convLang;
  const hasConversation = !!conv?.conversationId;

  const setConversationLanguage = async (code: string) => {
    setLangError(null);
    setTurnLang(null);
    const id = conv?.conversationId;
    if (!id) {
      setDraftConvLang(code);
      return;
    }
    try {
      const updated = await patchConversation(id, {
        answer_language: code === "auto" ? null : code,
      });
      dispatch({ type: "convPatched", conversation: updated });
    } catch (e) {
      setLangError(
        e instanceof Error && e.message
          ? `The language could not be changed: ${e.message}`
          : "The language could not be changed.",
      );
    }
  };

  const toggleStar = async () => {
    const id = conv?.conversationId;
    if (!id || starBusy) return;
    setStarBusy(true);
    setStarError(null);
    try {
      const updated = await patchConversation(id, { starred: !conv.starred });
      dispatch({ type: "convPatched", conversation: updated });
      notifyThreadsChanged();
    } catch (e) {
      setStarError(
        e instanceof Error && e.message ? e.message : "The conversation could not be starred.",
      );
    } finally {
      setStarBusy(false);
    }
  };

  // ---- asking ----
  const submit = useCallback(
    async (
      text: string,
      opts: {
        retryOf?: string | null;
        action?: "ask" | "consolidate";
        fromComposer?: boolean;
        /** R-141-25: "Continue in this thread" after a topic-switch pause. */
        topicSwitchChoice?: "continue";
        /** R-141-25: "Start a new chat" — send the question as turn 0 of a NEW conversation (the reset this
         * follows has not reached `stateRef` yet, so the current conversation is ignored explicitly). */
        newChat?: boolean;
      } = {},
    ) => {
      const q = text.trim();
      const action = opts.action ?? "ask";
      const cur = opts.newChat ? initialConvState : stateRef.current;
      // An empty query is allowed only with the consolidate action (API-CONTRACT §2). A question paused at a topic
      // switch (R-141-25) is not running: a new question or a choice replaces it.
      if (
        (!q && action !== "consolidate") ||
        (cur.running && cur.running.error === null && !cur.running.awaitingChoice)
      )
        return;
      if (action === "consolidate" && !cur.conversation?.conversationId) return;
      // Only a question sent FROM the composer empties it: Consolidate and Retry leave an unsent draft alone (r1 F3).
      if (opts.fromComposer) setQuery("");
      setActiveCite(null);
      setMarkHover(null);
      setRailHover(null);
      askAbortRef.current?.abort();
      const ctrl = new AbortController();
      askAbortRef.current = ctrl;
      const live = () => !ctrl.signal.aborted && cancelPendingRef.current !== ctrl;
      const lang = composerLang;
      dispatch({
        type: "convStart",
        userText: q,
        answerLanguage: lang,
        action,
        retryOf: opts.retryOf ?? null,
      });
      setTurnLang(null);
      setAnnounce("");
      let conversationId = cur.conversation?.conversationId ?? null;
      await askStream(
        {
          query: q,
          answer_language: lang,
          ...(conversationId ? { conversation_id: conversationId } : {}),
          ...(opts.retryOf ? { retry_of_trace_id: opts.retryOf } : {}),
          ...(action === "consolidate" ? { action: "consolidate" as const } : {}),
          ...(opts.topicSwitchChoice ? { topic_switch_choice: opts.topicSwitchChoice } : {}),
        },
        {
          onMeta: (m) => {
            if (cancelPendingRef.current === ctrl) {
              // OI-807: Cancel was pressed before this frame; now the server can be told which turn to stop.
              cancelPendingRef.current = null;
              ctrl.abort();
              if (m.conversation_id && m.trace_id)
                sendCancelRef.current(m.conversation_id, m.trace_id);
              return;
            }
            if (!live()) return;
            dispatch({ type: "convMeta", meta: m });
            if (m.conversation_id && m.conversation_id !== conversationId) {
              conversationId = m.conversation_id;
              writeKey("session", LAST_CONVERSATION_KEY, conversationId);
              navigate(conversationPath(conversationId), { replace: true });
            }
          },
          onProgress: (p) => {
            if (!live()) return;
            const sec = p as { section?: unknown; of?: unknown };
            dispatch({
              type: "convProgress",
              stage: p.stage,
              reasoningChars: p.reasoning_chars,
              section: typeof sec.section === "number" ? sec.section : undefined,
              of: typeof sec.of === "number" ? sec.of : undefined,
            });
          },
          onInterpretation: (i) =>
            live() && dispatch({ type: "convInterpretation", interpretation: i }),
          onNotice: (n) => live() && dispatch({ type: "convNotice", notice: n }),
          onTopicSwitchChoice: (c) => {
            if (!live()) return;
            dispatch({ type: "convChoice", notice: c.notice });
            setAnnounce("This looks like a new topic. Choose how to continue.");
          },
          onTitle: (t) => {
            // The title may land after `final` (the call runs in parallel with turn 0); `live()` is not required.
            dispatch({ type: "convTitle", conversationId: t.conversation_id, title: t.title });
            notifyThreadsChanged();
          },
          onToken: (t) => live() && dispatch({ type: "convToken", delta: t.delta }),
          onFinal: (f) => {
            if (!live()) return;
            dispatch({ type: "convFinal", final: f });
            setSelectedTurn(null); // the newest turn becomes "this turn"
            setAnnounce("The answer is ready.");
            notifyThreadsChanged();
            const id = f.conversation_id ?? conversationId;
            if (id) navigate(conversationPath(id, f.turn_index ?? null), { replace: true });
          },
          onError: (err) => {
            if (!live()) return;
            dispatch({ type: "convError", detail: err.detail });
            setAnnounce("The answer could not be completed.");
          },
        },
        fetch,
        { signal: ctrl.signal },
      );
      if (askAbortRef.current === ctrl) askAbortRef.current = null;
    },
    [composerLang, navigate],
  );

  const newConversation = () => {
    askAbortRef.current?.abort();
    askAbortRef.current = null;
    writeKey("session", LAST_CONVERSATION_KEY, null);
    resetUi();
    setDraftConvLang("auto");
    dispatch({ type: "convReset" });
    navigate("/ask");
    window.setTimeout(() => composerRef.current?.focus(), 0);
  };

  /** R-141-21 "Start new chat": a new conversation with the topic-switch question already in the composer (not
   * sent — the user may edit it first). */
  const startNewChatWith = (text: string) => {
    newConversation();
    setQuery(text);
    window.setTimeout(() => {
      const el = composerRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange?.(text.length, text.length);
    }, 0);
  };

  /** R-141-25 "Start a new chat" on a PAUSED question: a new conversation, and the question is sent there (the user
   * chose explicitly). */
  const askInNewChat = (text: string) => {
    newConversation();
    void submit(text, { newChat: true });
  };

  /** R-141-25 "Continue in this thread": the same question, answered here. A paused RETRY keeps its slot (Fable r1
   * m3): the retried trace goes with it, so the answer is the next attempt of that turn, not a new turn. */
  const continueHere = (text: string, retryOf: string | null) =>
    void submit(text, { topicSwitchChoice: "continue", retryOf });

  const dismissNotice = (key: string) =>
    setDismissedNotices((prev) => {
      const next = new Set(prev);
      next.add(key);
      writeDismissedNotices([...next]);
      return next;
    });

  /** OI-807: tell the server to stop the turn (only the Cancel button does: leaving the page, a new chat or another
   * conversation stop READING only, and the turn finishes server-side as before). A turn that finished first stays:
   * the conversation is reloaded to show it. Not tied to the aborted stream's signal. */
  const sendCancel = (conversationId: string, traceId: string) => {
    cancelConversationTurn(conversationId, traceId)
      .then((r) => {
        if (r === "finished") refreshConversation();
      })
      .catch((e: unknown) =>
        setConvFlash({
          tone: "error",
          text:
            e instanceof Error && e.message
              ? `The cancel did not reach the server: ${e.message}`
              : "The cancel did not reach the server.",
        }),
      );
  };

  sendCancelRef.current = sendCancel;

  const cancelRun = () => {
    const cur = stateRef.current;
    const run = cur.running;
    const conversationId = cur.conversation?.conversationId ?? null;
    const ctrl = askAbortRef.current;
    if (run && run.error === null && !run.awaitingChoice) {
      if (run.traceId && conversationId) {
        ctrl?.abort();
        sendCancel(conversationId, run.traceId);
      } else if (ctrl) {
        cancelPendingRef.current = ctrl; // no `meta` yet: cancel when it lands (onMeta)
      }
      // A NEW question goes back into an empty composer, so a cancel never loses it (a cancelled retry needs
      // nothing: the previous attempt shows again, with its own Retry).
      if (run.action !== "consolidate" && !run.retryOf && run.userText)
        setQuery((q) => (q.trim() ? q : run.userText));
    } else {
      ctrl?.abort();
    }
    askAbortRef.current = null;
    dispatch({ type: "convCancel" });
  };

  const consolidate = () => void submit("", { action: "consolidate" });

  /** Retry / Try again keep the turn's action: a consolidation is re-run as one (its user text is empty). */
  const retryTurn = (t: { userText: string; kind?: string }, retryOf: string | null) =>
    void submit(t.userText, {
      retryOf,
      action: t.kind === "consolidated" ? "consolidate" : "ask",
    });

  /** OI-805: export the conversation (or one turn) in the chosen format and save it under the server's file name. */
  const exportConversation = async (format: ExportFormat, turnIndex?: number) => {
    const id = stateRef.current.conversation?.conversationId;
    if (!id || exportBusy !== null) return;
    setExportBusy(turnIndex ?? "all");
    setConvFlash(null);
    try {
      const ex = await fetchConversationExportFile(id, turnIndex, format);
      if (saveBlobFile(ex.blob, ex.filename))
        setConvFlash({ tone: "ok", text: `Exported ${ex.filename}.` });
      else setConvFlash({ tone: "error", text: "This browser cannot save the export file." });
    } catch (e) {
      setConvFlash({
        tone: "error",
        text:
          e instanceof Error && e.message
            ? `The export failed: ${e.message}`
            : "The export failed.",
      });
    } finally {
      setExportBusy(null);
    }
  };

  const copyConversation = async () => {
    const cur = stateRef.current;
    const md = conversationMarkdown(
      cur.conversation?.title ?? "",
      cur.turns,
      cur.conversation?.sources ?? {},
    );
    const ok = await copyToClipboard(md);
    setConvFlash(
      ok
        ? { tone: "ok", text: "The conversation was copied as Markdown, with its sources." }
        : { tone: "error", text: "The conversation could not be copied." },
    );
  };

  /** A stored turn still running elsewhere: re-read the conversation (never re-run anything). */
  const refreshConversation = () => {
    const id = stateRef.current.conversation?.conversationId;
    if (!id) return;
    getConversation(id)
      .then((d) => {
        if (stateRef.current.conversation?.conversationId === id && !stateRef.current.running)
          dispatch({ type: "convLoaded", detail: d });
      })
      .catch((e: unknown) =>
        setConvFlash({ tone: "error", text: loadErrorText(e, "conversation") }),
      );
  };

  const notWhatYouMeant = (text: string) => {
    setQuery(text);
    window.setTimeout(() => {
      const el = composerRef.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange?.(text.length, text.length);
    }, 0);
  };

  // ---- citations ----
  const toggleHide = () => {
    setHideCites((h) => {
      writeKey("local", HIDE_CITES_KEY, h ? null : "1");
      return !h;
    });
  };
  const setCollapsed = (c: boolean) => {
    setRailCollapsed(c);
    writeKey("local", SOURCES_COLLAPSED_KEY, c ? "1" : null);
  };
  const selectCite = (n: number) => {
    setActiveCite(n);
    setActivation((a) => a + 1);
    if (railCollapsed) setCollapsed(false);
  };
  const jumpToText = (n: number) => {
    setActiveCite(n);
    setActivation((a) => a + 1);
    const scope =
      threadRef.current?.querySelector<HTMLElement>(`[data-turn="${effectiveSelected}"]`) ??
      threadRef.current;
    const el =
      scope?.querySelector<HTMLElement>(`[data-cite="${n}"]`) ??
      threadRef.current?.querySelector<HTMLElement>(`[data-cite="${n}"]`);
    if (el) {
      if (typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "center" });
      el.focus({ preventScroll: true });
    }
  };

  const turns = state.turns;
  const lastTurn = turns.length > 0 ? turns[turns.length - 1] : null;
  const effectiveSelected =
    selectedTurn !== null && turns.some((t) => t.turnIndex === selectedTurn)
      ? selectedTurn
      : (lastTurn?.turnIndex ?? null);
  const sources = conv?.sources;
  const groups = useMemo(
    () => railGroups(sources ?? {}, turns, effectiveSelected),
    [sources, turns, effectiveSelected],
  );
  const titles = useMemo(
    () => new Map(Object.values(sources ?? {}).map((s) => [s.citeN, citeName(s.citation)])),
    [sources],
  );
  const citeLabel = (n: number) => titles.get(n);
  const knownCites = useMemo(() => new Set(Object.keys(sources ?? {}).map(Number)), [sources]);
  const sourceCount = Object.keys(sources ?? {}).length;
  const railCount = groups.thisTurn.length + groups.earlier.length || sourceCount;

  // ---- rail resize (pointer + keyboard), as on the single-turn page ----
  const dragRef = useRef<{ x: number; w: number } | null>(null);
  const onResizeDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    dragRef.current = { x: e.clientX, w: railWidth };
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };
  const onResizeMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = dragRef.current;
    if (!d) return;
    setRailWidth(clampWidth(d.w + (d.x - e.clientX)));
  };
  const onResizeUp = () => {
    if (!dragRef.current) return;
    dragRef.current = null;
    writeKey("local", SOURCES_WIDTH_KEY, String(railWidth));
  };
  const onResizeKey = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    const step = e.shiftKey ? 48 : 16;
    let w = railWidth;
    if (e.key === "ArrowLeft") w = clampWidth(railWidth + step);
    else if (e.key === "ArrowRight") w = clampWidth(railWidth - step);
    else return;
    e.preventDefault();
    setRailWidth(w);
    writeKey("local", SOURCES_WIDTH_KEY, String(w));
  };

  // R-141-27: the pinned header's height, for the sources rail's sticky offset.
  const headRef = useRef<HTMLDivElement | null>(null);
  const [headH, setHeadH] = useState(0);
  useEffect(() => {
    const el = headRef.current;
    if (!el) return;
    const measure = () => setHeadH(el.offsetHeight);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const running = state.running;
  const isRunning = running !== null && running.error === null && !running.awaitingChoice;
  const loading = state.load === "loading";
  // The empty state is for a NEW conversation only: a stored one with no visible turn still shows its thread.
  const hero =
    !loading &&
    state.load !== "error" &&
    turns.length === 0 &&
    running === null &&
    !conv?.conversationId;
  const showRail = sourceCount > 0 && !loading;
  const canRetry = !!lastTurn?.traceId && running === null && hasConversation;
  const canConsolidate = hasConversation && running === null && consolidateReady(turns);
  const kbNotice = !!conv?.conversationId && conv.kbChanged && kbDismissed !== conv.conversationId;
  /** A [n] outside an answer (the user's text, a reading's focus) behaves like an answer mark (DESIGN §4.2). */
  const citesFor = (turnIndex: number | null): CiteHandlers => ({
    known: knownCites,
    activeCiteId: activeCite,
    hoverCiteId: railHover,
    onCiteClick: (n) => {
      if (turnIndex !== null) setSelectedTurn(turnIndex);
      selectCite(n);
    },
    onCiteHover: setMarkHover,
    citeLabel,
  });
  const consolidateHint = "conv-consolidate-hint";
  const consolidateButton = (label: string, variant: "secondary" | "ghost") => (
    <Button
      size="sm"
      variant={variant}
      onClick={consolidate}
      disabled={!canConsolidate}
      // The hint lives in the thread footer, which renders only once a turn is stored (r1 F7: never dangle).
      aria-describedby={canConsolidate || turns.length === 0 ? undefined : consolidateHint}
    >
      {label}
    </Button>
  );

  const languageOptions = (
    <>
      <option value="auto">Auto (question&apos;s language)</option>
      {(languages ?? []).map((l) => (
        <option key={l.code} value={l.code}>
          {l.native === l.name ? l.name : `${l.name} · ${l.native}`}
        </option>
      ))}
    </>
  );

  const header = (
    <PageHeader
      title={hero ? "Ask" : conv?.title || "Ask"}
      actions={
        <>
          {hasConversation && (
            <Button
              size="sm"
              variant="ghost"
              aria-pressed={conv?.starred === true}
              onClick={() => void toggleStar()}
              disabled={starBusy}
            >
              <span className={conv?.starred ? styles.starOn : styles.star}>
                <Icon name="saved" size={15} />
              </span>
              {conv?.starred ? "Starred" : "Star"}
            </Button>
          )}
          {hasConversation && consolidateButton("Consolidate", "secondary")}
          {hasConversation && (
            <ExportMenu
              label="Export conversation"
              onExport={(f) => void exportConversation(f)}
              disabled={exportBusy !== null || turns.length === 0}
            />
          )}
          {hasConversation && (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => void copyConversation()}
              disabled={turns.length === 0}
            >
              <Icon name="copy" size={15} />
              Copy conversation
            </Button>
          )}
          {!hero && (
            <Button size="sm" variant="ghost" onClick={newConversation}>
              New conversation
            </Button>
          )}
          <Button size="sm" variant="secondary" onClick={() => setOpenTrace(true)}>
            Open by trace ID
          </Button>
        </>
      }
    />
  );

  const composer = (
    <Composer
      ref={composerRef}
      value={query}
      onChange={setQuery}
      onSubmit={() => void submit(query, { fromComposer: true })}
      language={composerLang}
      onLanguageChange={(code) => (hero ? setDraftConvLang(code) : setTurnLang(code))}
      languages={languages}
      busy={isRunning}
      placement={hero ? "hero" : "docked"}
      languageLabel={hero ? "Answer in" : "This answer in"}
    />
  );

  const verifyFor = (t: ConvTurn) => (t.traceId ? verify[t.traceId] : undefined);

  const renderTurn = (t: ConvTurn) => {
    const isLast = t === lastTurn;
    const selected = t.turnIndex === effectiveSelected;
    const displayed = { ...t, query: t.userText || KIND_LABEL[t.kind] };
    const reading =
      t.reading && t.turnIndex > 0 ? (
        <ReadingChip
          reading={t.reading}
          onNotWhatYouMeant={
            isLast && running === null ? () => notWhatYouMeant(t.userText) : undefined
          }
          cites={citesFor(t.turnIndex)}
        />
      ) : null;
    const nKey = noticeKey(conv?.conversationId ?? null, t);
    const topicNotice =
      t.notice && t.turnIndex > 0 && !dismissedNotices.has(nKey) ? (
        <TopicSwitchNotice
          notice={t.notice}
          onStartNew={isRunning ? undefined : () => startNewChatWith(t.userText)}
          onDismiss={() => dismissNotice(nKey)}
        />
      ) : null;
    const readingBlock =
      reading || topicNotice ? (
        <>
          {reading}
          {topicNotice}
        </>
      ) : null;
    const retry =
      isLast && canRetry ? (
        <Button size="sm" variant="ghost" onClick={() => retryTurn(t, t.traceId)}>
          Retry
        </Button>
      ) : null;
    const question = <CiteText text={displayed.query} h={citesFor(t.turnIndex)} />;
    const wrapperProps = {
      "data-turn": t.turnIndex,
      "data-selected": selected ? "" : undefined,
      className: [styles.turnWrap, selected && turns.length > 1 ? styles.selected : ""]
        .filter(Boolean)
        .join(" "),
      "aria-label": `Turn ${t.turnIndex + 1}`,
      onClickCapture: () => setSelectedTurn(t.turnIndex),
      onFocusCapture: () => setSelectedTurn(t.turnIndex),
    };
    if (!turnAnswered(t)) {
      return (
        <section key={t.turnIndex} {...wrapperProps}>
          <h2 className={styles.question}>{question}</h2>
          {readingBlock}
          {t.stillRunning === true ? (
            <>
              <StatusLine tone="info">
                This turn is still running in another window or tab.
              </StatusLine>
              <div className={styles.turnActions}>
                <Button size="sm" variant="ghost" onClick={refreshConversation}>
                  Refresh
                </Button>
              </div>
            </>
          ) : (
            <>
              <StatusLine tone={t.interrupted ? "warn" : "error"}>
                {t.interrupted
                  ? retry
                    ? "This turn was interrupted before it finished — retry to run it again."
                    : "This turn was interrupted before it finished."
                  : `This turn did not finish: ${t.turnError ?? "no answer was stored."}`}
              </StatusLine>
              {retry && <div className={styles.turnActions}>{retry}</div>}
            </>
          )}
        </section>
      );
    }
    // OI-805 (R-141-28): every answered turn's head carries the export (no longer only a consolidated turn's).
    const exportTurn = hasConversation ? (
      <ExportMenu
        label={`Export turn ${t.turnIndex + 1}`}
        onExport={(f) => void exportConversation(f, t.turnIndex)}
        disabled={exportBusy !== null}
      />
    ) : null;
    const v = verifyFor(t);
    return (
      <section key={t.turnIndex} {...wrapperProps}>
        <AnswerTurn
          turn={displayed}
          question={question}
          activeCiteId={activeCite}
          hoverCiteId={railHover}
          hideCitations={hideCites}
          onToggleHide={toggleHide}
          onCiteClick={(n) => {
            setSelectedTurn(t.turnIndex);
            selectCite(n);
          }}
          onCiteHover={setMarkHover}
          citeLabel={citeLabel}
          onClaimSources={
            t.traceId ? (claim) => setClaimSources({ traceId: t.traceId!, claim }) : undefined
          }
          readingSlot={readingBlock}
          extraActions={
            exportTurn || retry ? (
              <>
                {exportTurn}
                {retry}
              </>
            ) : null
          }
          verifySlot={
            isAdmin && t.traceId ? (
              <VerifyButton
                traceId={t.traceId}
                state={verifyState}
                busy={verifyBusy === t.traceId}
                onBusy={(b) => setVerifyBusy(b ? t.traceId : null)}
                onResult={(r) =>
                  setVerify((m) => ({ ...m, [t.traceId!]: { result: r, error: null } }))
                }
                onError={(err) =>
                  setVerify((m) => ({
                    ...m,
                    [t.traceId!]: { result: m[t.traceId!]?.result ?? null, error: err },
                  }))
                }
              />
            ) : null
          }
          footer={
            t.traceId ? (
              <VerifyResults
                traceId={t.traceId}
                isAdmin={isAdmin}
                latest={v?.result ?? null}
                error={v?.error ?? null}
              />
            ) : null
          }
        />
      </section>
    );
  };

  return (
    <div
      className={pageStyles.page}
      style={hero ? undefined : ({ "--conv-head-h": `${headH}px` } as CSSProperties)}
      onKeyDown={(e) => {
        if (e.key === "Escape" && activeCite !== null && !(e.target instanceof HTMLTextAreaElement))
          setActiveCite(null);
      }}
    >
      {/* R-141-27: the header (title, Star, Consolidate, Export, Copy) stays pinned while the thread scrolls; its
          measured height offsets the sticky sources rail so the two never overlap. */}
      <div ref={headRef} className={hero ? undefined : styles.stickyHead} data-sticky-head={!hero}>
        {header}
      </div>
      <p className="visually-hidden" role="status" aria-live="polite">
        {announce}
      </p>

      {hero ? (
        <section className={pageStyles.hero} aria-label="Ask a question">
          <h2 className={pageStyles.heroTitle}>Ask the corpus</h2>
          <p className={pageStyles.heroLead}>
            Answers are written from your team&apos;s documents, and every statement links to the
            passage it came from. Ask follow-ups to go deeper — each one keeps the conversation.
          </p>
          {composer}
        </section>
      ) : (
        <div
          className={[
            pageStyles.layout,
            showRail ? pageStyles.withRail : "",
            showRail && railCollapsed ? pageStyles.railCollapsed : "",
          ]
            .filter(Boolean)
            .join(" ")}
          style={{ "--sources-w": `${railWidth}px` } as CSSProperties}
        >
          <section className={pageStyles.thread} aria-label="Conversation" aria-busy={isRunning}>
            <a
              href="#ask-composer"
              className={pageStyles.skip}
              onClick={(e) => {
                e.preventDefault();
                composerRef.current?.focus();
              }}
            >
              Skip to question
            </a>
            {hasConversation && (
              <div className={styles.convBar}>
                <label className={styles.convLang}>
                  <span>Conversation language</span>
                  <select
                    className={styles.select}
                    value={convLang}
                    onChange={(e) => void setConversationLanguage(e.target.value)}
                  >
                    {languageOptions}
                  </select>
                </label>
                {langError && <StatusLine tone="error">{langError}</StatusLine>}
                {starError && <StatusLine tone="error">{starError}</StatusLine>}
                {convFlash && (
                  <StatusLine tone={convFlash.tone === "ok" ? "ok" : "error"}>
                    {convFlash.text}
                  </StatusLine>
                )}
              </div>
            )}
            {kbNotice && (
              <KbChangedNotice onDismiss={() => setKbDismissed(conv?.conversationId ?? null)} />
            )}
            {conv && !hasConversation && turns.length > 0 && !running && (
              <p className={styles.note} role="note">
                <Icon name="info" size={15} />
                This answer is from before conversations. Asking here starts a new conversation.
              </p>
            )}
            <div className={[pageStyles.turns, styles.thread].join(" ")} ref={threadRef}>
              {loading && (
                <div className={pageStyles.loading} role="status" aria-label="Opening conversation">
                  <span className={pageStyles.skelQ} />
                  <span className={pageStyles.skelLine} />
                  <span className={pageStyles.skelLine} />
                  <span className={pageStyles.skelLineShort} />
                </div>
              )}
              {state.load === "error" && (
                <div className={pageStyles.error}>
                  <StatusLine tone="error">{state.loadError}</StatusLine>
                  <div className={pageStyles.errorActions}>
                    <Button size="sm" variant="secondary" onClick={() => setOpenTrace(true)}>
                      Open another trace ID
                    </Button>
                    <Button size="sm" variant="ghost" onClick={newConversation}>
                      New conversation
                    </Button>
                  </div>
                </div>
              )}

              {!loading &&
                turns
                  .filter((t) => t.turnIndex !== running?.turnIndex || !running?.retryOf)
                  .map(renderTurn)}

              {running && (
                <section
                  className={styles.turnWrap}
                  aria-label={
                    running.error
                      ? "Turn that failed"
                      : running.awaitingChoice
                        ? "Question waiting for your choice"
                        : "Turn in progress"
                  }
                >
                  <h2 className={styles.question}>
                    {running.userText ? (
                      <CiteText text={running.userText} h={citesFor(null)} />
                    ) : (
                      KIND_LABEL[running.action === "consolidate" ? "consolidated" : "initial"]
                    )}
                  </h2>
                  {running.reading && (
                    <ReadingChip reading={running.reading} cites={citesFor(null)} />
                  )}
                  {running.notice && (
                    <TopicSwitchNotice
                      notice={running.notice}
                      live
                      choice={
                        running.awaitingChoice
                          ? {
                              onNewChat: () => askInNewChat(running.userText),
                              onContinue: () => continueHere(running.userText, running.retryOf),
                            }
                          : undefined
                      }
                    />
                  )}
                  {!running.awaitingChoice && (
                    <StageStepper
                      steps={running.steps}
                      reasoningChars={running.reasoningChars}
                      draftChars={running.draftChars}
                      running={running.error === null}
                      startedAt={running.startedAt}
                      section={running.section}
                    />
                  )}
                  {running.awaitingChoice ? null : running.error === null ? (
                    <div className={styles.turnActions}>
                      <Button size="sm" variant="ghost" onClick={cancelRun}>
                        Cancel
                      </Button>
                    </div>
                  ) : (
                    <div className={pageStyles.error}>
                      <StatusLine tone="error">
                        The answer could not be completed: {running.error}
                      </StatusLine>
                      <div className={pageStyles.errorActions}>
                        <Button
                          size="sm"
                          variant="primary"
                          onClick={() =>
                            // A failure after `meta` is a new attempt of THAT trace (API-CONTRACT §2), not a new turn (U-2).
                            retryTurn(
                              {
                                userText: running.userText,
                                kind: running.action === "consolidate" ? "consolidated" : undefined,
                              },
                              running.retryOf ?? running.traceId,
                            )
                          }
                        >
                          Try again
                        </Button>
                        <Button size="sm" variant="ghost" onClick={cancelRun}>
                          Dismiss
                        </Button>
                      </div>
                    </div>
                  )}
                </section>
              )}
            </div>
            {hasConversation && turns.length > 0 && (
              <div className={styles.threadFooter}>
                {consolidateButton("Consolidate the conversation", "ghost")}
                <span className={styles.hint} id={consolidateHint}>
                  {canConsolidate
                    ? "One organised answer from every turn, with the same source numbers — no new search."
                    : running !== null
                      ? "Available when the current turn has finished."
                      : answeredCount(turns) >= CONSOLIDATE_MIN_TURNS
                        ? "Needs two answers with evidence (consolidations do not count)."
                        : "Available once two questions have answers."}
                </span>
              </div>
            )}
          </section>

          <div className={pageStyles.dock} id="ask-composer">
            {composer}
          </div>

          {showRail && (
            <aside className={pageStyles.sources} aria-label="Sources">
              {!railCollapsed && (
                <div
                  className={pageStyles.resizer}
                  role="separator"
                  aria-orientation="vertical"
                  aria-label="Resize sources"
                  aria-valuemin={RAIL_MIN}
                  aria-valuemax={RAIL_MAX}
                  aria-valuenow={railWidth}
                  tabIndex={0}
                  onPointerDown={onResizeDown}
                  onPointerMove={onResizeMove}
                  onPointerUp={onResizeUp}
                  onPointerCancel={onResizeUp}
                  onKeyDown={onResizeKey}
                />
              )}
              {railCollapsed ? (
                <button
                  type="button"
                  className={pageStyles.railTab}
                  onClick={() => setCollapsed(false)}
                  aria-label={`Show sources (${railCount})`}
                >
                  <Icon name="chevron-left" size={16} />
                  <span>Sources</span>
                  <span className={pageStyles.count}>{railCount}</span>
                </button>
              ) : (
                <>
                  <div className={pageStyles.sourcesHead}>
                    <h2 className={pageStyles.sourcesTitle}>
                      Sources <span className={pageStyles.count}>{sourceCount}</span>
                    </h2>
                    <IconButton
                      icon="chevron-right"
                      label="Collapse sources"
                      size="sm"
                      className={pageStyles.collapse}
                      onClick={() => setCollapsed(true)}
                    />
                  </div>
                  <div className={pageStyles.sourcesBody} data-rail-scroll="">
                    <ConversationSources
                      groups={groups}
                      activeSource={activeCite !== null ? (sources?.[activeCite] ?? null) : null}
                      activeCiteId={activeCite}
                      activation={activation}
                      hoverCiteId={markHover ?? railHover}
                      onSelect={selectCite}
                      onHover={setRailHover}
                      onJumpToText={jumpToText}
                    />
                  </div>
                </>
              )}
            </aside>
          )}
        </div>
      )}

      {claimSources && (
        <SourcesDrawer
          traceId={claimSources.traceId}
          marker={`claim:${claimSources.claim}`}
          onClose={() => setClaimSources(null)}
        />
      )}

      <OpenTraceDialog
        open={openTrace}
        onClose={() => setOpenTrace(false)}
        onOpen={(id) => {
          setOpenTrace(false);
          navigate(`/ask/${encodeURIComponent(id)}`);
        }}
      />
    </div>
  );
}
