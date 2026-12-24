// Rail thread lists: "Saved" (OI-784, GET /saved) and "Recent" (the user's
// last 20 questions, GET /traces?mine=1&limit=20). Both endpoints belong to
// the backend lane's contract (plan section 6, B2/B3); until they exist, or on
// any error, a list is simply empty: the rail never shows an error for them.
//
// Items are modelled as THREADS so multi-turn conversations (OI-789) can live
// here later: today each thread has exactly one turn and opens /ask/:traceId.
import { useCallback, useEffect, useState } from "react";

import { api } from "../../api/client";

export interface ThreadItem {
  /** The trace that opens the thread (/ask/:traceId). */
  traceId: string;
  /** Display text: the saved name, or the question. */
  title: string;
  /** ISO timestamp when known. */
  ts: string | null;
}

/** Window event a view dispatches after it creates or saves an answer, so the
 * rail lists refresh without a navigation. */
export const THREADS_CHANGED_EVENT = "km:threads-changed";

export function notifyThreadsChanged(): void {
  window.dispatchEvent(new Event(THREADS_CHANGED_EVENT));
}

function rows(payload: unknown): Record<string, unknown>[] {
  const list = Array.isArray(payload)
    ? payload
    : payload &&
        typeof payload === "object" &&
        Array.isArray((payload as { items?: unknown }).items)
      ? (payload as { items: unknown[] }).items
      : [];
  return list.filter((r): r is Record<string, unknown> => !!r && typeof r === "object");
}

function str(v: unknown): string | null {
  return typeof v === "string" && v.length > 0 ? v : null;
}

/** Defensive parse of GET /traces?mine=1 rows: {trace_id, ts, query}. */
export function parseRecent(payload: unknown): ThreadItem[] {
  return rows(payload).flatMap((r) => {
    const traceId = str(r.trace_id);
    if (!traceId) return [];
    return [{ traceId, title: str(r.query) ?? "Untitled question", ts: str(r.ts) }];
  });
}

/** Defensive parse of GET /saved rows: {trace_id, name, created_at, query?}. */
export function parseSaved(payload: unknown): ThreadItem[] {
  return rows(payload).flatMap((r) => {
    const traceId = str(r.trace_id);
    if (!traceId) return [];
    return [
      {
        traceId,
        title: str(r.name) ?? str(r.query) ?? "Saved answer",
        ts: str(r.created_at) ?? str(r.ts),
      },
    ];
  });
}

async function fetchList(path: string, parse: (p: unknown) => ThreadItem[]) {
  try {
    return parse(await api<unknown>(path, { redirectOn401: false }));
  } catch {
    return [];
  }
}

/** Loads both lists when `enabled` (a signed-in user), refreshing on
 * `refreshKey` changes and on THREADS_CHANGED_EVENT. */
export function useThreads(
  enabled: boolean,
  refreshKey?: unknown,
): { saved: ThreadItem[]; recent: ThreadItem[] } {
  const [saved, setSaved] = useState<ThreadItem[]>([]);
  const [recent, setRecent] = useState<ThreadItem[]>([]);
  const [tick, setTick] = useState(0);

  const bump = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    window.addEventListener(THREADS_CHANGED_EVENT, bump);
    return () => window.removeEventListener(THREADS_CHANGED_EVENT, bump);
  }, [bump]);

  useEffect(() => {
    if (!enabled) {
      setSaved([]);
      setRecent([]);
      return;
    }
    let cancelled = false;
    void Promise.all([
      fetchList("/saved", parseSaved),
      fetchList("/traces?mine=1&limit=20", parseRecent),
    ]).then(([s, r]) => {
      if (cancelled) return;
      setSaved(s);
      setRecent(r);
    });
    return () => {
      cancelled = true;
    };
  }, [enabled, refreshKey, tick]);

  return { saved, recent };
}
