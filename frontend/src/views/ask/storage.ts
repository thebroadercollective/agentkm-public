// Browser-side conveniences for the Ask page. Every access is wrapped: storage can be absent or throw
// (private windows, blocked site data) and the page must work without it.

/** sessionStorage: the last answer's trace id, so returning to /ask restores it (OI-783). */
export const LAST_TRACE_KEY = "km-ask-last-trace";
/** sessionStorage: the last conversation (session 141), so returning to /ask resumes it while the lever is on. */
export const LAST_CONVERSATION_KEY = "km-ask-last-conversation";
/** localStorage: the Hide citations display switch (OI-786). */
export const HIDE_CITES_KEY = "km-ask-hide-citations";
/** localStorage: the sources rail width (px) and collapsed state. */
export const SOURCES_WIDTH_KEY = "km-ask-sources-width";
export const SOURCES_COLLAPSED_KEY = "km-ask-sources-collapsed";

type Store = "local" | "session";

function store(kind: Store): Storage | null {
  try {
    return kind === "local" ? window.localStorage : window.sessionStorage;
  } catch {
    return null;
  }
}

export function readKey(kind: Store, key: string): string | null {
  try {
    return store(kind)?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

export function writeKey(kind: Store, key: string, value: string | null): void {
  try {
    const s = store(kind);
    if (!s) return;
    if (value === null) s.removeItem(key);
    else s.setItem(key, value);
  } catch {
    /* storage unavailable: the convenience is simply not remembered */
  }
}

/** Copy text to the clipboard; resolves false when no clipboard path works. */
export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall through to the legacy path */
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}
