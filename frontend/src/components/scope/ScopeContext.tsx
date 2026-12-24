// Personal User Stores (session 142 lane E-UI, PUS-T5.1, PUS-P5-X4): the scope the app is in, Team corpus or My
// documents, and the user's store summary (GET /me/store, one read per signed-in user).
//
// The provider is the ONLY writer of the request scope that client.ts and sse.ts put on every scripted request
// (api/scope.ts). It writes it synchronously inside `setScope`, before React re-renders, so the effects of the
// views that remount on the switch already read the new scope. The selector is offered only when the store is
// enabled (CONTRACTS C-C 3.3: `enabled` is false for no store AND for a frozen one), and the scope falls back to
// corpus whenever the store is not usable, or when any request is refused with the fixed switched-off /
// not-enabled body; that refusal is kept as a message the shell shows (never a generic "HTTP 403").
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";

import {
  type RequestScope,
  getRequestScope,
  onScopeRefusal,
  scopeRefusalText,
  setRequestScope,
} from "../../api/scope";
import { type MyStore, getMyStore } from "../../api/store";
import { LAST_CONVERSATION_KEY, LAST_TRACE_KEY, writeKey } from "../../views/ask/storage";

const SCOPE_KEY = "km-scope";

export interface ScopeState {
  scope: RequestScope;
  setScope: (scope: RequestScope) => void;
  /** GET /me/store as last read; null before the first read, when signed out, or when the read failed. */
  store: MyStore | null;
  refreshStore: () => Promise<MyStore | null>;
  /** The screen text of the last scope refusal, until dismissed. */
  refusal: string | null;
  clearRefusal: () => void;
  /** False while a remembered `mine` waits for the store read: the routed view is held so that it reads once, in
   * the right scope, instead of first reading the team corpus with no header. */
  ready: boolean;
}

const CORPUS_ONLY: ScopeState = {
  scope: "corpus",
  setScope: () => {},
  store: null,
  refreshStore: () => Promise.resolve(null),
  refusal: null,
  clearRefusal: () => {},
  ready: true,
};

const ScopeContext = createContext<ScopeState>(CORPUS_ONLY);

/** The Ask page's per-tab restore pointers (last answer, last conversation) name an object of ONE scope; a scope
 * change drops them, so the Ask page of the new scope never reopens the old scope's object (a 404). */
function dropRestorePointers(): void {
  writeKey("session", LAST_TRACE_KEY, null);
  writeKey("session", LAST_CONVERSATION_KEY, null);
}

/** The scope state; outside a provider (every pre-PUS test) it is corpus-only, as the app was before. */
export function useScope(): ScopeState {
  return useContext(ScopeContext);
}

function readStoredScope(): RequestScope {
  try {
    return window.sessionStorage.getItem(SCOPE_KEY) === "mine" ? "mine" : "corpus";
  } catch {
    return "corpus";
  }
}

function writeStoredScope(scope: RequestScope): void {
  try {
    window.sessionStorage.setItem(SCOPE_KEY, scope);
  } catch {
    // Non-fatal: the in-memory scope still applies.
  }
}

function forgetStoredScope(): void {
  try {
    window.sessionStorage.removeItem(SCOPE_KEY);
  } catch {
    // Non-fatal: `wanted` is reset in memory.
  }
}

export interface ScopeProviderProps {
  /** The signed-in user's id; null when signed out (no store read, scope corpus); undefined while not yet known. */
  userId: string | null | undefined;
  children: ReactNode;
}

export function ScopeProvider({ userId, children }: ScopeProviderProps) {
  const [scope, setScopeState] = useState<RequestScope>(() => getRequestScope());
  const [store, setStore] = useState<MyStore | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const wanted = useRef<RequestScope>(readStoredScope());
  const [ready, setReady] = useState(() => wanted.current !== "mine");
  const current = useRef<RequestScope>(scope);

  const apply = useCallback((next: RequestScope) => {
    current.current = next;
    setRequestScope(next);
    setScopeState(next);
  }, []);

  const setScope = useCallback(
    (next: RequestScope) => {
      wanted.current = next;
      writeStoredScope(next);
      if (next === "mine") setRefusal(null);
      if (next !== current.current) dropRestorePointers();
      apply(next);
    },
    [apply],
  );

  const refreshStore = useCallback(async (): Promise<MyStore | null> => {
    try {
      const s = await getMyStore();
      setStore(s);
      return s;
    } catch {
      setStore(null);
      return null;
    }
  }, []);

  // One read of the store per signed-in user; the scope is `mine` only while the store is enabled.
  useEffect(() => {
    let cancelled = false;
    if (userId === undefined) return;
    if (userId === null) {
      // A sign-out forgets the remembered scope: the next user of this tab starts in the team corpus.
      setStore(null);
      wanted.current = "corpus";
      forgetStoredScope();
      apply("corpus");
      setReady(true);
      return;
    }
    // A (new) user: until his store is read, a wanted `mine` holds the routed view, and nothing reads in the
    // previous user's scope.
    apply("corpus");
    setReady(wanted.current !== "mine");
    void (async () => {
      const s = await refreshStore();
      if (cancelled) return;
      apply(s?.enabled === true && wanted.current === "mine" ? "mine" : "corpus");
      setReady(true);
    })();
    return () => {
      cancelled = true;
    };
  }, [userId, refreshStore, apply]);

  // A store switched off (or never enabled) while in use: say so, fall back to the team corpus, re-read the store.
  // Only a refusal IN scope mine re-reads: GET /me/store itself answers the fixed 403 for a store whose purge is
  // requested, and re-reading on that refusal would loop.
  useEffect(
    () =>
      onScopeRefusal((detail) => {
        setRefusal(scopeRefusalText(detail));
        if (current.current !== "mine") return;
        dropRestorePointers();
        apply("corpus");
        void refreshStore();
      }),
    [apply, refreshStore],
  );

  // Leaving the provider (sign-out, unmount in a test) puts the module scope back to corpus.
  useEffect(() => () => setRequestScope("corpus"), []);

  const value = useMemo<ScopeState>(
    () => ({
      scope,
      setScope,
      store,
      refreshStore,
      refusal,
      clearRefusal: () => setRefusal(null),
      ready,
    }),
    [scope, setScope, store, refreshStore, refusal, ready],
  );
  return <ScopeContext.Provider value={value}>{children}</ScopeContext.Provider>;
}

export interface StaticScopeProviderProps {
  scope: RequestScope;
  store?: MyStore | null;
  children: ReactNode;
}

/** A fixed scope with no store read: the tests of the views and the kitchen sink. Like the provider, it writes the
 * module request scope, so the requests of the views below it carry the matching header. */
export function StaticScopeProvider({ scope, store = null, children }: StaticScopeProviderProps) {
  useState(() => {
    setRequestScope(scope);
    return scope;
  });
  useEffect(() => {
    setRequestScope(scope);
  }, [scope]);
  const value = useMemo<ScopeState>(
    () => ({
      scope,
      setScope: () => {},
      store,
      refreshStore: () => Promise.resolve(store),
      refusal: null,
      clearRefusal: () => {},
      ready: true,
    }),
    [scope, store],
  );
  return <ScopeContext.Provider value={value}>{children}</ScopeContext.Provider>;
}
