// Rail list of conversations (session 141, DESIGN §4.4; API-CONTRACT v1 §3): GET /conversations, newest first,
// with a filter (all / starred / archived). Refreshes on navigation and on THREADS_CHANGED_EVENT, like the rail's
// other lists; any failure is an empty list (the rail never shows an error for its lists).
import { useCallback, useEffect, useState } from "react";

import { listConversations, patchConversation } from "../../api/endpoints";
import type { Conversation, ConversationPatch, ConversationSummary } from "../../api/types";
import { THREADS_CHANGED_EVENT, notifyThreadsChanged } from "./useThreads";

/** Window event carrying the PATCHed conversation (its `detail`) after a rail rename / star / archive, so the open
 * conversation page shows the same title and state as the rail (lane E2E: the header kept the old title). */
export const CONVERSATION_PATCHED_EVENT = "km:conversation-patched";

export function notifyConversationPatched(c: Conversation): void {
  window.dispatchEvent(new CustomEvent<Conversation>(CONVERSATION_PATCHED_EVENT, { detail: c }));
}

export type ConversationFilter = "all" | "starred" | "archived";

export const CONVERSATION_LIST_LIMIT = 50;

export function filterQuery(filter: ConversationFilter) {
  if (filter === "starred")
    return { starred: true, archived: false, limit: CONVERSATION_LIST_LIMIT };
  if (filter === "archived") return { archived: true, limit: CONVERSATION_LIST_LIMIT };
  return { archived: false, limit: CONVERSATION_LIST_LIMIT };
}

/** Where a row opens: the conversation, or (a pre-0063 single trace, `materialised: false`) the trace. */
export function conversationHref(c: ConversationSummary): string | null {
  if (c.conversation_id) return `/ask/c/${encodeURIComponent(c.conversation_id)}`;
  if (c.trace_id) return `/ask/${encodeURIComponent(c.trace_id)}`;
  return null;
}

export function useConversations(
  enabled: boolean,
  filter: ConversationFilter,
  refreshKey?: unknown,
): {
  items: ConversationSummary[];
  update: (id: string, patch: ConversationPatch) => Promise<boolean>;
} {
  const [items, setItems] = useState<ConversationSummary[]>([]);
  const [tick, setTick] = useState(0);
  const bump = useCallback(() => setTick((t) => t + 1), []);

  useEffect(() => {
    window.addEventListener(THREADS_CHANGED_EVENT, bump);
    return () => window.removeEventListener(THREADS_CHANGED_EVENT, bump);
  }, [bump]);

  useEffect(() => {
    if (!enabled) {
      setItems([]);
      return;
    }
    let cancelled = false;
    listConversations(filterQuery(filter))
      .then((rows) => !cancelled && setItems(Array.isArray(rows) ? rows : []))
      .catch(() => !cancelled && setItems([]));
    return () => {
      cancelled = true;
    };
  }, [enabled, filter, refreshKey, tick]);

  /** PATCH one conversation (owner only); true on success. Other views refresh through the event. */
  const update = useCallback(async (id: string, patch: ConversationPatch) => {
    try {
      const updated = await patchConversation(id, patch);
      if (updated && typeof updated === "object") notifyConversationPatched(updated);
      notifyThreadsChanged();
      return true;
    } catch {
      return false;
    }
  }, []);

  return { items, update };
}
