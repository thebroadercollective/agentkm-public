// Personal User Stores (session 142 lane E-UI, PUS-T5.1; CONTRACTS C-C section 3.1): the request scope.
//
// Every scoped route reads the scope from the request header `X-KM-Scope` (`corpus`, the default when the header is
// absent, or `mine`). The scope is never put in a body, a query string or a path. This module holds the ONE scope
// that every scripted request of the app carries: `request()` in client.ts and the /ask stream in sse.ts both read
// `scopeHeaders()`, so no view can forget it. The React side (components/scope/ScopeContext.tsx) is the only writer.
//
// What the browser fetches WITHOUT script (an image element, a plain link) carries no custom header and so always
// arrives as scope `corpus`: anything of a personal store fetched that way must come from the always-personal family
// `/me/store/*` (C-C 3.1). `isScopedApiUrl` names the scoped routes so a test can refuse an `src`/`href` that points
// at one, and `personalSafeImageUrl` drops such a URL at render time.

export type RequestScope = "corpus" | "mine";

export const SCOPE_HEADER = "X-KM-Scope";

/** The fixed 403 bodies of a personal-scope route (km.pus.scope DETAIL_NOT_ENABLED / DETAIL_SWITCHED_OFF). */
export const DETAIL_NOT_ENABLED = "personal store is not enabled";
export const DETAIL_SWITCHED_OFF = "your personal store is switched off";

let current: RequestScope = "corpus";
type RefusalListener = (detail: string) => void;
const listeners = new Set<RefusalListener>();

export function getRequestScope(): RequestScope {
  return current;
}

/** Only the scope provider calls this (and tests). */
export function setRequestScope(scope: RequestScope): void {
  current = scope;
}

/** The header every scripted request carries: none in scope `corpus` (absent = corpus), `X-KM-Scope: mine` else. */
export function scopeHeaders(): Record<string, string> {
  return current === "mine" ? { [SCOPE_HEADER]: "mine" } : {};
}

/** True for the two fixed 403 bodies of a personal-scope refusal. */
export function isScopeRefusal(status: number, detail: string): boolean {
  return status === 403 && (detail === DETAIL_NOT_ENABLED || detail === DETAIL_SWITCHED_OFF);
}

/** The screen text of a scope refusal (never the generic "HTTP 403"). */
export function scopeRefusalText(detail: string): string {
  return detail === DETAIL_SWITCHED_OFF
    ? "Your personal store is switched off. An administrator has paused it; your documents are kept, but you " +
        "cannot upload to it or ask it until it is switched back on."
    : "Your personal store is not enabled. Ask an administrator to enable it.";
}

/** client.ts reports every scope refusal here; the scope provider listens and shows the message. */
export function onScopeRefusal(listener: RefusalListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function reportScopeRefusal(detail: string): void {
  for (const l of listeners) l(detail);
}

/** Path prefixes of the routes that read `X-KM-Scope` (km.api: ask, conversations, saved, traces, documents, chunks,
 * answers, pages, entities, tensions, review, probe). `/me/store/*` is always personal and `/derived/pages/*` is
 * corpus-only; neither reads the header. */
const SCOPED_PREFIXES = [
  "/ask",
  "/conversations",
  "/saved",
  "/traces",
  "/documents",
  "/chunks",
  "/answers",
  "/pages",
  "/entities",
  "/tensions",
  "/review",
  "/admin/review",
  "/admin/tensions",
  "/probe",
];

function pathOf(url: string): string {
  try {
    return new URL(url, "http://local.invalid").pathname;
  } catch {
    return url;
  }
}

/** True when a URL names a route whose answer depends on the scope header (so a header-less fetch reads corpus). */
export function isScopedApiUrl(url: string): boolean {
  const p = pathOf(url);
  return SCOPED_PREFIXES.some((pre) => p === pre || p.startsWith(`${pre}/`));
}

/** The app's own (SPA) routes, from App.tsx's route table. A plain link to one is a NAVIGATION (km.api.spa serves
 * index.html to a text/html GET), not a header-less API read, so it is allowed even where a path prefix is shared
 * with an API route (`/pages/:id`, `/entities/:id`, `/ask/c/:id`). */
const SPA_ROUTES: RegExp[] = [
  /^\/$/,
  /^\/ask(?:\/[^/]+)?$/,
  /^\/ask\/c\/[^/]+$/,
  /^\/saved$/,
  /^\/inspector(?:\/[^/]+)?$/,
  /^\/browse$/,
  /^\/pages\/[^/]+(?:\/diff)?$/,
  /^\/entities\/[^/]+$/,
  /^\/admin$/,
  /^\/review$/,
  /^\/tensions$/,
  /^\/my-documents$/,
  /^\/login$/,
];

export function isSpaRoute(url: string): boolean {
  const p = pathOf(url);
  return SPA_ROUTES.some((re) => re.test(p));
}

/** An attribute value the browser would fetch WITHOUT the scope header from a scoped API route: every `src`, and an
 * `href` that is not a navigation to an app route. */
export function isHeaderlessScopedFetch(attr: "src" | "href", url: string): boolean {
  if (!isScopedApiUrl(url)) return false;
  return attr === "src" || !isSpaRoute(url);
}

export const PERSONAL_PAGE_PREFIX = "/me/store/pages/";

/** In scope `mine` a page image may come only from `/me/store/pages/` (an image element cannot carry the header);
 * any other URL is dropped (null) rather than rendered. In scope `corpus` the URL is returned unchanged. */
export function personalSafeImageUrl(
  url: string | null | undefined,
  scope: RequestScope,
): string | null {
  if (!url) return null;
  if (scope !== "mine") return url;
  return pathOf(url).startsWith(PERSONAL_PAGE_PREFIX) ? url : null;
}
