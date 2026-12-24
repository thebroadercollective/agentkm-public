// The Inspector's conversation-turn panel (session 141 lane UIWIRE; DESIGN §10): for a trace that is a turn of a
// conversation, what the turn was given and decided — the user's text, the READING (kind, standalone query, focus),
// the history it used (verbatim / question-only / dropped, with token estimates), carried vs fresh source numbers,
// the budget split, the degradations it recorded, a consolidated turn's pointer to its record — and a link to the
// conversation listing its turns.
//
// It reads `turn_context` exactly as GET /traces/{id} returns it. The record's keys are the turn pipeline's (lane
// TURN) and may grow, so nothing here assumes a key exists: a known section renders what is present, a missing
// section is omitted, and every key no section claims is shown under "Other recorded fields" (never dropped).
// A single-shot trace (no conversation_id) renders nothing: the Inspector stays today's.
import { type ReactNode, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { getConversation } from "../api/endpoints";
import type { ConversationTurn, TraceRow, TurnKind } from "../api/types";
import { Badge, StatusLine } from "../components/ui";
import { KIND_LABEL, conversationPath } from "./ask/conversationModel";
import styles from "./InspectorConversation.module.css";

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const isPrim = (v: unknown) => v === null || ["string", "number", "boolean"].includes(typeof v);

/** The trace row as the conversation build extends it (fields beyond the pinned TraceRow are read defensively). */
export type ConversationTraceRow = TraceRow & {
  turn_context?: unknown;
  turn_kind?: unknown;
  user_text?: unknown;
  attempt?: unknown;
  standalone_query?: unknown;
};

/** `snake_case` -> "Snake case". */
export function humanKey(k: string): string {
  const s = k.replace(/[_-]+/g, " ").trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : k;
}

function fmtNumber(n: number): string {
  return Number.isInteger(n) ? n.toLocaleString("en-US") : String(n);
}

/** One recorded value as text (primitives, lists of primitives) or null when it needs a nested view. */
export function valueText(v: unknown): string | null {
  if (v === null || v === undefined) return "—";
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "number") return fmtNumber(v);
  if (typeof v === "string") return v === "" ? "(empty)" : v;
  if (Array.isArray(v) && v.every(isPrim)) {
    if (v.length === 0) return "none";
    return v.map((x) => (typeof x === "number" ? fmtNumber(x) : String(x))).join(", ");
  }
  return null;
}

/** A list of global numbers as "[3], [5]"; anything else as text. */
function numbersText(v: unknown): string | null {
  if (Array.isArray(v) && v.length > 0 && v.every((x) => typeof x === "number"))
    return v.map((n) => `[${n}]`).join(", ");
  return valueText(v);
}

function KeyValues({ obj, depth = 0, omit = [] }: { obj: Obj; depth?: number; omit?: string[] }) {
  const keys = Object.keys(obj).filter((k) => !omit.includes(k));
  if (keys.length === 0) return null;
  return (
    <dl className={styles.kv}>
      {keys.map((k) => (
        <div key={k} className={styles.kvRow}>
          <dt>{humanKey(k)}</dt>
          <dd>
            <Value v={obj[k]} depth={depth + 1} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Value({ v, depth }: { v: unknown; depth: number }): ReactNode {
  const t = valueText(v);
  if (t !== null) return t;
  if (isObj(v) && depth < 3) return <KeyValues obj={v} depth={depth} />;
  return <pre className={styles.json}>{JSON.stringify(v, null, 2)}</pre>;
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className={styles.section} aria-label={title}>
      <h3 className={styles.h3}>{title}</h3>
      {children}
    </section>
  );
}

const TREATMENT: Record<string, string> = {
  verbatim: "verbatim",
  focus: "verbatim (focus turn)",
  question_only: "question only",
  dropped: "dropped",
};

/** The per-turn history decisions, wherever the record keeps them. */
function historyDecisions(history: unknown, ctx: Obj): Obj[] | null {
  const cands = [isObj(history) ? history.decisions : null, ctx.history_decisions, history];
  for (const c of cands)
    if (Array.isArray(c) && c.every(isObj) && c.some((d) => "treatment" in d)) return c;
  return null;
}

function HistorySection({ ctx }: { ctx: Obj }) {
  const history = ctx.history;
  const decisions = historyDecisions(history, ctx);
  const summary = isObj(history) ? history : null;
  if (!decisions && !summary) return null;
  return (
    <Section title="History used">
      {decisions && (
        <table className={styles.table}>
          <thead>
            <tr>
              <th scope="col">Earlier turn</th>
              <th scope="col">Given as</th>
              <th scope="col">Est. tokens</th>
            </tr>
          </thead>
          <tbody>
            {decisions.map((d, i) => {
              const ti = typeof d.turn_index === "number" ? d.turn_index + 1 : "?";
              const tr = typeof d.treatment === "string" ? d.treatment : "";
              return (
                <tr key={`${String(d.turn_index)}-${i}`}>
                  <td>Turn {ti}</td>
                  <td>{TREATMENT[tr] ?? (tr || "—")}</td>
                  <td className={styles.num}>{valueText(d.est_tokens)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {decisions && decisions.length === 0 && <p className={styles.muted}>No earlier turns.</p>}
      {summary && <KeyValues obj={summary} omit={["decisions"]} />}
    </Section>
  );
}

const CARRIED_KEYS = ["carried", "carried_numbers"];
const FRESH_KEYS = ["fresh", "fresh_numbers"];

function SourcesSection({ ctx }: { ctx: Obj }) {
  const carriedKey = CARRIED_KEYS.find((k) => k in ctx);
  const freshKey = FRESH_KEYS.find((k) => k in ctx);
  if (!carriedKey && !freshKey) return null;
  const carried = carriedKey ? ctx[carriedKey] : undefined;
  return (
    <Section title="Carried vs fresh sources">
      <dl className={styles.kv}>
        {carriedKey &&
          (isObj(carried) ? (
            Object.keys(carried).map((k) => (
              <div key={k} className={styles.kvRow}>
                <dt>Carried · {k.replace(/_/g, " ")}</dt>
                <dd>
                  {numbersText(carried[k]) ?? <Value v={carried[k]} depth={1} />}
                  {k === "missing" &&
                    Array.isArray(carried[k]) &&
                    (carried[k] as unknown[]).length > 0 && (
                      <>
                        {" "}
                        <Badge tone="warn">no longer available</Badge>
                      </>
                    )}
                </dd>
              </div>
            ))
          ) : (
            <div className={styles.kvRow}>
              <dt>Carried</dt>
              <dd>{numbersText(carried) ?? <Value v={carried} depth={1} />}</dd>
            </div>
          ))}
        {freshKey && (
          <div className={styles.kvRow}>
            <dt>Fresh (this turn&apos;s search)</dt>
            <dd>{numbersText(ctx[freshKey]) ?? <Value v={ctx[freshKey]} depth={1} />}</dd>
          </div>
        )}
      </dl>
    </Section>
  );
}

const BUDGET_KEYS = ["budget", "budget_split"];

function degradationName(d: unknown): string {
  if (typeof d === "string") return d;
  if (isObj(d)) {
    for (const k of ["class", "degradation", "name", "kind"])
      if (typeof d[k] === "string") return d[k] as string;
  }
  return "degradation";
}

const CONSOLIDATION_PATH: Record<string, string> = {
  single: "Single call",
  outline: "Outline, then sections",
};

/** A consolidated turn's counts-only pointer (DESIGN §6.7 Rev 2.4): path, sections, model calls, and where the
 * full record is kept (the answer's post-check). Any other shape is shown as recorded. */
function ConsolidationSection({ value }: { value: unknown }) {
  if (value === undefined) return null;
  if (!isObj(value))
    return (
      <Section title="Consolidation">
        <Value v={value} depth={1} />
      </Section>
    );
  const path = typeof value.path === "string" ? value.path : null;
  return (
    <Section title="Consolidation">
      <dl className={styles.kv}>
        {path && (
          <div className={styles.kvRow}>
            <dt>Path</dt>
            <dd>{CONSOLIDATION_PATH[path] ?? path}</dd>
          </div>
        )}
        {"sections" in value && (
          <div className={styles.kvRow}>
            <dt>Sections</dt>
            <dd>
              <Value v={value.sections} depth={1} />
            </dd>
          </div>
        )}
        {"calls" in value && (
          <div className={styles.kvRow}>
            <dt>Model calls</dt>
            <dd>
              <Value v={value.calls} depth={1} />
            </dd>
          </div>
        )}
        {typeof value.record === "string" && (
          <div className={styles.kvRow}>
            <dt>Full record</dt>
            <dd>
              in the answer&apos;s post-check (<code>{value.record}</code>)
            </dd>
          </div>
        )}
      </dl>
      <KeyValues obj={value} omit={["path", "sections", "calls", "record"]} depth={1} />
    </Section>
  );
}

/** The keys the named sections render; every other key goes to "Other recorded fields". */
const CLAIMED = new Set([
  "consolidation",
  "interpretation",
  "history",
  "history_decisions",
  ...CARRIED_KEYS,
  ...FRESH_KEYS,
  ...BUDGET_KEYS,
  "degradations",
  "warnings",
]);

const READING_MAIN = [
  "kind",
  "standalone_query",
  "focus_cites",
  "focus_turn",
  "correction",
  "degraded",
];

function ReadingSection({ value }: { value: unknown }) {
  if (!isObj(value)) return null;
  const kind = typeof value.kind === "string" ? value.kind : null;
  return (
    <Section title="Reading">
      <dl className={styles.kv}>
        {kind && (
          <div className={styles.kvRow}>
            <dt>Kind</dt>
            <dd>{KIND_LABEL[kind as TurnKind] ?? kind}</dd>
          </div>
        )}
        {"standalone_query" in value && (
          <div className={styles.kvRow}>
            <dt>Searched for</dt>
            <dd>{valueText(value.standalone_query) ?? "—"}</dd>
          </div>
        )}
        {"focus_cites" in value && (
          <div className={styles.kvRow}>
            <dt>Focus sources</dt>
            <dd>{numbersText(value.focus_cites) ?? "—"}</dd>
          </div>
        )}
        {"focus_turn" in value && (
          <div className={styles.kvRow}>
            <dt>Focus turn</dt>
            <dd>
              {typeof value.focus_turn === "number" ? `Turn ${value.focus_turn + 1}` : "none"}
            </dd>
          </div>
        )}
        {"correction" in value && (
          <div className={styles.kvRow}>
            <dt>Correction</dt>
            <dd>{valueText(value.correction)}</dd>
          </div>
        )}
        {"degraded" in value && (
          <div className={styles.kvRow}>
            <dt>Degraded</dt>
            <dd>
              {value.degraded === true ? (
                <Badge tone="warn">yes — read as a new question</Badge>
              ) : (
                valueText(value.degraded)
              )}
            </dd>
          </div>
        )}
      </dl>
      <KeyValues obj={value} omit={READING_MAIN} />
    </Section>
  );
}

function ConversationTurns({
  conversationId,
  traceId,
}: {
  conversationId: string;
  traceId: string;
}) {
  const [turns, setTurns] = useState<ConversationTurn[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setTurns(null);
    setError(null);
    let cancelled = false;
    getConversation(conversationId)
      .then((d) => {
        if (cancelled) return;
        const list = Array.isArray(d?.turns) ? d.turns : [];
        setTurns([...list].sort((a, b) => a.turn_index - b.turn_index));
      })
      .catch((e: unknown) => {
        if (!cancelled)
          setError(e instanceof Error && e.message ? e.message : "it could not be read");
      });
    return () => {
      cancelled = true;
    };
  }, [conversationId]);
  if (error)
    return (
      <StatusLine tone="warn">
        The conversation&apos;s turns could not be listed: {error}
      </StatusLine>
    );
  if (turns === null) return <p className={styles.muted}>Listing the conversation&apos;s turns…</p>;
  if (turns.length === 0)
    return <p className={styles.muted}>The conversation has no visible turn.</p>;
  return (
    <ol className={styles.turns} aria-label="Turns of this conversation">
      {turns.map((t) => {
        const here = t.trace_id === traceId;
        const label = `Turn ${t.turn_index + 1} · ${KIND_LABEL[t.turn_kind] ?? t.turn_kind}`;
        return (
          <li key={t.trace_id} className={here ? styles.here : undefined}>
            {here ? (
              <span aria-current="page">{label} (this trace)</span>
            ) : (
              <Link to={`/inspector/${encodeURIComponent(t.trace_id)}`}>{label}</Link>
            )}
            {t.attempts > 1 && (
              <span className={styles.muted}>
                {" "}
                · attempt {t.attempt} of {t.attempts}
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}

export function ConversationTurnPanel({ trace }: { trace: TraceRow }) {
  const t = trace as ConversationTraceRow;
  const conversationId = typeof t.conversation_id === "string" ? t.conversation_id : null;
  if (!conversationId) return null;
  const turnIndex = typeof t.turn_index === "number" ? t.turn_index : null;
  const kind = typeof t.turn_kind === "string" ? t.turn_kind : null;
  const userText = typeof t.user_text === "string" ? t.user_text : (t.query ?? "");
  const ctx = isObj(t.turn_context) ? t.turn_context : null;
  const budgetKey = ctx ? BUDGET_KEYS.find((k) => k in ctx) : undefined;
  const degr = ctx ? (Array.isArray(ctx.degradations) ? ctx.degradations : ctx.warnings) : null;
  const other = ctx ? Object.keys(ctx).filter((k) => !CLAIMED.has(k)) : [];

  return (
    <section className={styles.panel} aria-labelledby="inspector-conv-heading">
      <div className={styles.head}>
        <h2 id="inspector-conv-heading" className={styles.h2}>
          Conversation turn
        </h2>
        <p className={styles.sub}>
          {turnIndex !== null ? `Turn ${turnIndex + 1}` : "A turn"}
          {kind ? ` · ${KIND_LABEL[kind as TurnKind] ?? kind}` : ""}
          {typeof t.attempt === "number" ? ` · attempt ${t.attempt}` : ""}
          {" · "}
          <Link to={conversationPath(conversationId, turnIndex)}>Open the conversation</Link>
        </p>
      </div>

      <Section title="User text">
        <p className={styles.userText}>
          {userText || <span className={styles.muted}>(empty — a consolidation)</span>}
        </p>
      </Section>

      {!ctx && (
        <p className={styles.muted} role="note">
          No turn record was stored for this trace (a turn made before conversations, or one that
          stopped before it was recorded).
        </p>
      )}
      {ctx && <ReadingSection value={ctx.interpretation} />}
      {ctx && <HistorySection ctx={ctx} />}
      {ctx && <SourcesSection ctx={ctx} />}
      {ctx && <ConsolidationSection value={ctx.consolidation} />}
      {ctx && budgetKey && (
        <Section title="Budget split">
          {isObj(ctx[budgetKey]) ? (
            <KeyValues obj={ctx[budgetKey] as Obj} />
          ) : (
            <Value v={ctx[budgetKey]} depth={1} />
          )}
        </Section>
      )}
      {ctx && Array.isArray(degr) && (
        <Section title="Degradations">
          {degr.length === 0 ? (
            <p className={styles.muted}>None recorded.</p>
          ) : (
            <ul className={styles.list}>
              {degr.map((d, i) => (
                <li key={i}>
                  <Badge tone="warn">{degradationName(d)}</Badge>
                  {isObj(d) && (
                    <KeyValues obj={d} omit={["class", "degradation", "name", "kind"]} />
                  )}
                </li>
              ))}
            </ul>
          )}
        </Section>
      )}
      {ctx && other.length > 0 && (
        <Section title="Other recorded fields">
          <KeyValues obj={Object.fromEntries(other.map((k) => [k, ctx[k]]))} />
        </Section>
      )}

      <Section title="The conversation">
        <ConversationTurns conversationId={conversationId} traceId={trace.trace_id} />
      </Section>
    </section>
  );
}
