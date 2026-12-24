// The Ask page (session 138 lane L-A; plan PLAN-UI-r1 §3 + r2 folds). A thread (one turn today; OI-789
// conversations stack turns later) beside a sources rail. Ask -> a stage stepper while the answer is made
// (no draft text, OI-777) -> the verified answer with numbered source marks -> any statement checked against
// its source in one click. Stored answers open at /ask/:traceId exactly as delivered (OI-783).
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
import { Navigate, useNavigate, useParams } from "react-router-dom";

import { ApiError, api } from "../api/client";
import { getAnswerLanguages, getTrace, getVerifyConfig } from "../api/endpoints";
import { askStream } from "../api/sse";
import type { AnswerLanguage, Citation, TraceRow, UserCtx, VerificationResult } from "../api/types";
import { LanguageDirections, directionMap } from "../components/bidi";
import { CitationRail, citeName } from "../components/CitationRail";
import { SourcesDrawer } from "../components/SourcesDrawer";
import { notifyThreadsChanged } from "../components/shell/useThreads";
import { Button, Icon, IconButton, PageHeader, Spinner, StatusLine } from "../components/ui";
import styles from "./Ask.module.css";
import { AnswerTurn } from "./ask/AnswerTurn";
import { ConversationAsk } from "./ask/ConversationAsk";
import { Composer } from "./ask/Composer";
import { OpenTraceDialog } from "./ask/OpenTraceDialog";
import { SaveButton } from "./ask/SaveButton";
import { StageStepper } from "./ask/StageStepper";
import { VerifyButton, type VerifyConfigState, VerifyResults } from "./ask/VerifyPanel";
import { displayAnswer, markedCiteIds } from "./ask/answerText";
import { useConversationsLever } from "../components/shell/lever";
import {
  HIDE_CITES_KEY,
  LAST_TRACE_KEY,
  SOURCES_COLLAPSED_KEY,
  SOURCES_WIDTH_KEY,
  readKey,
  writeKey,
} from "./ask/storage";
import { type Turn, askReducer, initialAskState } from "./askReducer";
import { useScope } from "../components/scope/ScopeContext";

/** Example prompts for the empty state — one per first-class language, about the corpus as a whole. A
 * `gated` prompt shows only when GET /ask/languages lists its language (fa lands dark, Farsi DESIGN §2.8). */
export const EXAMPLE_PROMPTS: { lang: string; text: string; gated?: boolean }[] = [
  { lang: "en", text: "Give an overview of what the documents cover" },
  { lang: "ru", text: "Какие темы освещены в документах?" },
  { lang: "zh", text: "这些文档中有哪些相互矛盾的说法？" },
  { lang: "es", text: "¿Sobre qué temas hay más fuentes?" },
  // NEEDS NATIVE CHECK (Farsi DESIGN §2.10 item 6): not yet signed off by a native reader.
  { lang: "fa", text: "اسناد به چه موضوعاتی می\u200cپردازند؟", gated: true },
];

/** The example prompts to show: every ungated one, plus a gated one only when its language is supported. */
export function visibleExamples(codes: readonly string[] | null) {
  return EXAMPLE_PROMPTS.filter((p) => !p.gated || (codes ?? []).includes(p.lang));
}

const RAIL_MIN = 280;
const RAIL_MAX = 560;
const RAIL_DEFAULT = 360;

function clampWidth(n: number): number {
  return Math.round(Math.min(RAIL_MAX, Math.max(RAIL_MIN, n)));
}

/** A stored trace -> the turn the page renders, exactly as delivered. Null when it has no answer row. */
export function turnFromTrace(t: TraceRow): Turn | null {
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
  };
}

/** Session 141: the Ask route. GET /ask/languages `conversations: true` (API-CONTRACT v1 §1) renders the
 * conversation page; false, absent, a failure — or not known yet — renders TODAY's single-turn page, unchanged
 * (DESIGN §2.6 dark by default). A conversation link (/ask/c/:id) waits for the lever and, with the lever off,
 * falls back to /ask. */
export function Ask() {
  const { conversationId } = useParams<{ conversationId?: string }>();
  const lever = useConversationsLever();
  if (lever === true) return <ConversationAsk />;
  if (conversationId !== undefined) {
    if (lever === false) return <Navigate to="/ask" replace />;
    return (
      <div className={styles.page}>
        <Spinner label="Opening conversation" />
      </div>
    );
  }
  return <SingleAsk />;
}

/** Today's single-turn Ask page (session 138), rendered while `[conversation].enabled` is false. */
export function SingleAsk() {
  const { traceId: routeTrace } = useParams<{ traceId?: string }>();
  const navigate = useNavigate();
  const [state, dispatch] = useReducer(askReducer, initialAskState);
  const stateRef = useRef(state);
  stateRef.current = state;

  const [query, setQuery] = useState("");
  const [language, setLanguage] = useState("auto");
  const [languages, setLanguages] = useState<AnswerLanguage[] | null>(null);
  // Farsi DESIGN §2.10 item 1: content direction comes from the registry's `direction` (never a frontend list).
  const directions = useMemo(() => directionMap(languages), [languages]);
  const [user, setUser] = useState<UserCtx | null>(null);

  const [activeCite, setActiveCite] = useState<number | null>(null);
  const [activation, setActivation] = useState(0);
  // Review n2: a mark hovered in the prose lights its rail entry; only a RAIL hover makes the other marks recede.
  const [markHover, setMarkHover] = useState<number | null>(null);
  const [railHover, setRailHover] = useState<number | null>(null);
  const [hideCites, setHideCites] = useState(() => readKey("local", HIDE_CITES_KEY) === "1");

  const [railWidth, setRailWidth] = useState(() => {
    const n = Number(readKey("local", SOURCES_WIDTH_KEY));
    return Number.isFinite(n) && n > 0 ? clampWidth(n) : RAIL_DEFAULT;
  });
  const [railCollapsed, setRailCollapsed] = useState(
    () => readKey("local", SOURCES_COLLAPSED_KEY) === "1",
  );

  const [verifyState, setVerifyState] = useState<VerifyConfigState>({ kind: "loading" });
  const [verifyResult, setVerifyResult] = useState<VerificationResult | null>(null);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [verifyBusy, setVerifyBusy] = useState(false);

  const [openTrace, setOpenTrace] = useState(false);
  /** A tension callout pole's claim whose sources are open in the drawer (review m9). */
  const [claimSources, setClaimSources] = useState<string | null>(null);
  const threadRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  /** The running ask's stream (review m1): aborted on "Cancel", a new ask, or leaving the page. */
  const askAbortRef = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      askAbortRef.current?.abort();
    },
    [],
  );

  // Supported answer languages (OI-780) — also the placeholder's cycle set (OI-788).
  useEffect(() => {
    let cancelled = false;
    getAnswerLanguages()
      .then((r) => !cancelled && setLanguages(Array.isArray(r?.languages) ? r.languages : null))
      .catch(() => !cancelled && setLanguages(null));
    return () => {
      cancelled = true;
    };
  }, []);

  // Who is asking (Verify is admin-only).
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

  const resetTurnUi = () => {
    setActiveCite(null);
    setMarkHover(null);
    setRailHover(null);
    setVerifyResult(null);
    setVerifyError(null);
    setClaimSources(null);
  };

  // Route: /ask/:traceId opens a stored answer; /ask restores the last one (sessionStorage pointer).
  useEffect(() => {
    const cur = stateRef.current;
    if (routeTrace) {
      writeKey("session", LAST_TRACE_KEY, routeTrace);
      if (cur.phase === "running") return;
      if (cur.turn?.traceId === routeTrace) return; // the live answer we just delivered
      resetTurnUi();
      dispatch({ type: "load", traceId: routeTrace });
      let cancelled = false;
      getTrace(routeTrace)
        .then((t) => {
          if (cancelled) return;
          const turn = turnFromTrace(t);
          if (turn) dispatch({ type: "loaded", turn });
          else
            dispatch({
              type: "loadError",
              traceId: routeTrace,
              detail: "This question has no stored answer.",
            });
        })
        .catch((e: unknown) => {
          if (cancelled) return;
          dispatch({
            type: "loadError",
            traceId: routeTrace,
            detail:
              e instanceof ApiError && e.status === 404
                ? "No answer with this trace ID is visible to you."
                : e instanceof Error
                  ? e.message
                  : "The answer could not be opened.",
          });
        });
      return () => {
        cancelled = true;
      };
    }
    if (cur.phase === "running" || cur.turn !== null) return;
    const last = readKey("session", LAST_TRACE_KEY);
    if (last) navigate(`/ask/${encodeURIComponent(last)}`, { replace: true });
    return undefined;
  }, [routeTrace, navigate]);

  const submit = useCallback(
    async (text?: string) => {
      const q = (text ?? query).trim();
      if (!q || stateRef.current.phase === "running") return;
      resetTurnUi();
      setQuery("");
      askAbortRef.current?.abort();
      const ctrl = new AbortController();
      askAbortRef.current = ctrl;
      const live = () => !ctrl.signal.aborted;
      dispatch({ type: "start", query: q, answerLanguage: language });
      // Review m12: the URL never names the previous answer while (or after) this one runs or fails; the
      // restore pointer is cleared too, so a reload after a failure does not reopen the old answer.
      writeKey("session", LAST_TRACE_KEY, null);
      navigate("/ask", { replace: true });
      let traceId: string | null = null;
      await askStream(
        { query: q, answer_language: language },
        {
          onMeta: (m) => {
            if (!live()) return;
            traceId = m.trace_id;
            dispatch({ type: "meta", traceId: m.trace_id });
          },
          onProgress: (p) =>
            live() &&
            dispatch({ type: "progress", stage: p.stage, reasoningChars: p.reasoning_chars }),
          onToken: (t) => live() && dispatch({ type: "token", delta: t.delta }),
          onFinal: (f) => {
            if (!live()) return;
            dispatch({ type: "final", final: f });
            notifyThreadsChanged();
            if (traceId) {
              writeKey("session", LAST_TRACE_KEY, traceId);
              navigate(`/ask/${encodeURIComponent(traceId)}`);
            }
          },
          onError: (err) => live() && dispatch({ type: "error", detail: err.detail }),
        },
        fetch,
        { signal: ctrl.signal },
      );
      if (askAbortRef.current === ctrl) askAbortRef.current = null;
    },
    [query, language, navigate],
  );

  const newQuestion = () => {
    askAbortRef.current?.abort(); // review m1: a running ask is cancelled, never left streaming
    askAbortRef.current = null;
    writeKey("session", LAST_TRACE_KEY, null);
    resetTurnUi();
    dispatch({ type: "reset" });
    navigate("/ask");
    window.setTimeout(() => composerRef.current?.focus(), 0);
  };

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
    const el = threadRef.current?.querySelector<HTMLElement>(`[data-cite="${n}"]`);
    if (el) {
      if (typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "center" });
      el.focus({ preventScroll: true });
    }
  };

  const turn = state.turn;
  const turnCitations = turn?.citations;
  const citations: Citation[] = useMemo(() => turnCitations ?? [], [turnCitations]);
  // Review M4: the cite ids the displayed answer text actually marks (the rail lists these first).
  const turnMarkdown = turn?.markdown;
  const turnPostCheck = turn?.postCheck;
  const citedIds = useMemo(
    () => markedCiteIds(displayAnswer(turnMarkdown, turnPostCheck).body),
    [turnMarkdown, turnPostCheck],
  );
  const citedCount = citations.filter((c) => citedIds.has(c.cite_id)).length;
  const railCount = citedCount > 0 ? citedCount : citations.length;
  const titles = useMemo(
    () => new Map(citations.map((c) => [c.cite_id, citeName(c)])),
    [citations],
  );
  const citeLabel = (n: number) => titles.get(n);

  // ---- rail resize (pointer + keyboard) ----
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

  const running = state.phase === "running";
  const hero = state.phase === "idle" && !turn;
  const showRail = !!turn && turn.citations !== null && citations.length > 0 && !running;

  const header = (
    <PageHeader
      title="Ask"
      actions={
        <>
          {!hero && (
            <Button size="sm" variant="ghost" onClick={newQuestion}>
              {running ? "Cancel" : "New question"}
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
      onSubmit={() => void submit()}
      language={language}
      onLanguageChange={setLanguage}
      languages={languages}
      busy={running}
      placement={hero ? "hero" : "docked"}
    />
  );

  return (
    <LanguageDirections.Provider value={directions}>
      <div
        className={styles.page}
        onKeyDown={(e) => {
          if (
            e.key === "Escape" &&
            activeCite !== null &&
            !(e.target instanceof HTMLTextAreaElement)
          )
            setActiveCite(null);
        }}
      >
        {header}

        {hero ? (
          <section className={styles.hero} aria-label="Ask a question">
            <h2 className={styles.heroTitle}>Ask the corpus</h2>
            <p className={styles.heroLead}>
              Answers are written from your team&apos;s documents, and every statement links to the
              passage it came from.
            </p>
            {composer}
            <div className={styles.examples} aria-label="Example questions">
              {visibleExamples(languages ? languages.map((l) => l.code) : null).map((p) => (
                <button
                  key={p.lang}
                  type="button"
                  className={styles.example}
                  lang={p.lang}
                  dir="auto"
                  onClick={() => {
                    setQuery(p.text);
                    composerRef.current?.focus();
                  }}
                >
                  {p.text}
                </button>
              ))}
            </div>
          </section>
        ) : (
          <div
            className={[
              styles.layout,
              showRail ? styles.withRail : "",
              showRail && railCollapsed ? styles.railCollapsed : "",
            ]
              .filter(Boolean)
              .join(" ")}
            style={{ "--sources-w": `${railWidth}px` } as CSSProperties}
          >
            <section className={styles.thread} aria-label="Thread">
              {/* Review M1: one keystroke from the top of the thread to the question field. */}
              <a
                href="#ask-composer"
                className={styles.skip}
                onClick={(e) => {
                  e.preventDefault();
                  composerRef.current?.focus();
                }}
              >
                Skip to question
              </a>
              <div className={styles.turns} ref={threadRef}>
                {state.phase === "loading" && (
                  <div className={styles.loading} role="status" aria-label="Opening answer">
                    <span className={styles.skelQ} />
                    <span className={styles.skelLine} />
                    <span className={styles.skelLine} />
                    <span className={styles.skelLineShort} />
                  </div>
                )}

                {(running || (state.phase === "error" && !turn && state.query)) && (
                  <div className={styles.pending}>
                    <h2 className={styles.pendingQuestion}>{state.query}</h2>
                    <StageStepper
                      steps={state.steps}
                      reasoningChars={state.reasoningChars}
                      draftChars={state.draftChars}
                      running={running}
                      startedAt={state.startedAt}
                    />
                  </div>
                )}

                {state.phase === "error" && (
                  <div className={styles.error}>
                    <StatusLine tone="error">
                      {state.query ? "The answer could not be completed: " : ""}
                      {state.error}
                    </StatusLine>
                    <div className={styles.errorActions}>
                      {state.query ? (
                        <Button
                          size="sm"
                          variant="primary"
                          onClick={() => void submit(state.query)}
                        >
                          Try again
                        </Button>
                      ) : (
                        <Button size="sm" variant="secondary" onClick={() => setOpenTrace(true)}>
                          Open another trace ID
                        </Button>
                      )}
                      <Button size="sm" variant="ghost" onClick={newQuestion}>
                        New question
                      </Button>
                    </div>
                  </div>
                )}

                {turn && !running && state.phase !== "loading" && (
                  <AnswerTurn
                    turn={turn}
                    activeCiteId={activeCite}
                    hoverCiteId={railHover !== null && citedIds.has(railHover) ? railHover : null}
                    hideCitations={hideCites}
                    onToggleHide={toggleHide}
                    onCiteClick={selectCite}
                    onCiteHover={setMarkHover}
                    citeLabel={citeLabel}
                    onClaimSources={turn.traceId ? setClaimSources : undefined}
                    saveSlot={
                      turn.traceId ? <SaveButton traceId={turn.traceId} query={turn.query} /> : null
                    }
                    verifySlot={
                      isAdmin && turn.traceId ? (
                        <VerifyButton
                          traceId={turn.traceId}
                          state={verifyState}
                          busy={verifyBusy}
                          onBusy={setVerifyBusy}
                          onResult={(r) => {
                            setVerifyError(null);
                            setVerifyResult(r);
                          }}
                          onError={setVerifyError}
                        />
                      ) : null
                    }
                    footer={
                      turn.traceId ? (
                        <VerifyResults
                          traceId={turn.traceId}
                          isAdmin={isAdmin}
                          latest={verifyResult}
                          error={verifyError}
                        />
                      ) : null
                    }
                  />
                )}
              </div>
            </section>

            {/* Review M1: the composer comes BEFORE the sources in DOM order (the grid still places it under the
              answer), so a keyboard user reaches the question field without walking the whole rail. */}
            <div className={styles.dock} id="ask-composer">
              {composer}
            </div>

            {showRail && (
              <aside className={styles.sources} aria-label="Sources">
                {!railCollapsed && (
                  <div
                    className={styles.resizer}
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
                    className={styles.railTab}
                    onClick={() => setCollapsed(false)}
                    aria-label={`Show sources (${railCount})`}
                  >
                    <Icon name="chevron-left" size={16} />
                    <span>Sources</span>
                    <span className={styles.count}>{railCount}</span>
                  </button>
                ) : (
                  <>
                    <div className={styles.sourcesHead}>
                      <h2 className={styles.sourcesTitle}>
                        Sources <span className={styles.count}>{railCount}</span>
                      </h2>
                      <IconButton
                        icon="chevron-right"
                        label="Collapse sources"
                        size="sm"
                        className={styles.collapse}
                        onClick={() => setCollapsed(true)}
                      />
                    </div>
                    <div className={styles.sourcesBody} data-rail-scroll="">
                      <CitationRail
                        citations={citations}
                        activeCiteId={activeCite}
                        activation={activation}
                        hoverCiteId={markHover ?? railHover}
                        onSelect={selectCite}
                        onHover={setRailHover}
                        onJumpToText={jumpToText}
                        citedIds={citedIds}
                      />
                    </div>
                  </>
                )}
              </aside>
            )}
          </div>
        )}

        {turn?.traceId && (
          <SourcesDrawer
            traceId={turn.traceId}
            marker={claimSources ? `claim:${claimSources}` : null}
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
    </LanguageDirections.Provider>
  );
}
